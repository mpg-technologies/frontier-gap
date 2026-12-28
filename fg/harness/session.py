"""One harness round: `exec` the adapter's command in the session's container, stream its JSON lines through the
adapter's parser, and stop the session (remove its container) the moment it passes its deadline or cost budget."""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from collections import deque
from typing import Callable

from fg.eval.config import Price
from fg.eval.redact import scrub
from fg.harness.adapters import ADAPTERS
from fg.harness.containers import (
    AGENT_ENV_BUILD, Containers, PodmanUnavailable, build_network, judge_network,
)
from fg.harness.types import ContainerSpec, RoundBudget, RoundResult, Session, message_item

TICK = 1.0  # longest wait between budget checks while the harness is quiet
EXIT_GRACE = 10.0  # how long a harness may take to exit after its round ended
STDERR_LINES = 20
PINS = "/etc/fg/packages.txt"  # where a session finds the pinned package versions
_EOF = object()
PODMAN_ERROR = 125  # `podman exec` itself failed (container gone, podman broken): infrastructure, resumable
NOT_RUNNABLE = (126, 127)  # the command could not run in the container: the agent image is wrong


class Harness:
    def __init__(self, containers: Containers, prices: dict[str, Price], image: str, now=time.time):
        self.containers, self.prices, self.image, self.now = containers, prices, image, now

    def start(self, s: Session) -> None:
        """Write the harness config into the home folder and start the session's idle container (at session start
        and on resume: the harness's own session files are in the home folder)."""
        adapter = ADAPTERS[s.role.harness]
        s.home.mkdir(parents=True, exist_ok=True)
        s.work.mkdir(parents=True, exist_ok=True)
        adapter.write_config(s.home, s.role, self.prices)
        env = adapter.env(s.role, self.prices)
        if not s.judge:
            env = {**AGENT_ENV_BUILD, **env}
        network = judge_network(s.run_id) if s.judge else build_network(s.run_id)
        mounts = {s.home: "/home/agent", s.work: "/work"}
        if s.packages:
            mounts[s.packages] = f"{PINS}:ro"
            env = {**env, "PIP_CONSTRAINT": PINS, "UV_CONSTRAINT": PINS}
        self.containers.start(ContainerSpec(s.container, self.image, mounts, env, [network]))

    def stop(self, s: Session) -> None:
        self.containers.remove(s.container)

    def round(self, s: Session, message: str, budget: RoundBudget,
              on_session_id: Callable[[str], None]) -> RoundResult:
        """Run one round. ``on_session_id`` is called (and ``s.harness_session_id`` set) as soon as the harness
        names its session, so a crash mid-round can still resume it. timeout / over_budget remove the container.
        Raises PodmanUnavailable when podman cannot run the round at all."""
        adapter = ADAPTERS[s.role.harness]
        parser = adapter.parser(budget.prior_cost_usd, self.prices, s.role)
        proc = self.containers.exec(s.container, adapter.argv(s, message))  # PodmanUnavailable propagates
        lines: queue.Queue = queue.Queue()
        stderr: deque[str] = deque(maxlen=STDERR_LINES)
        out_thread = threading.Thread(target=_pump, args=(proc.stdout, lines.put), daemon=True)

        def keep_stderr(line) -> None:
            if line is not _EOF:
                stderr.append(line.rstrip("\n"))
        err_thread = threading.Thread(target=_pump, args=(proc.stderr, keep_stderr), daemon=True)
        out_thread.start()
        err_thread.start()
        status: str | None = None
        events = 0
        reported = False
        try:
            while True:
                now = self.now()
                if budget.deadline is not None and now > budget.deadline:
                    status = "timeout"
                    break
                wait = TICK if budget.deadline is None else max(0.0, min(TICK, budget.deadline - now))
                try:
                    line = lines.get(timeout=wait)
                except queue.Empty:
                    continue
                if line is _EOF:
                    break
                event = _event(line)
                if event is None:
                    continue
                events += 1
                parser.feed(event)
                if parser.session_id and not reported:
                    reported = True
                    s.harness_session_id = parser.session_id
                    on_session_id(parser.session_id)
                if budget.max_cost_usd is not None and parser.session_cost_usd > budget.max_cost_usd:
                    status = "over_budget"
                    break
                if parser.ended:
                    break
            if status is not None:  # the session ends here
                self.containers.remove(s.container)
                _end(proc, 0)
            else:
                _end(proc, EXIT_GRACE)
        except BaseException:
            # Ctrl-C, or an error in on_session_id or a parser: nothing would bound the harness any more, so the
            # session's container goes (the home and work folders stay, so the session can be resumed).
            try:
                self.containers.remove(s.container)
            finally:
                _end(proc, 0)
            raise
        finally:
            for thread, stream in ((out_thread, proc.stdout), (err_thread, proc.stderr)):
                thread.join(timeout=2)
                if stream is not None:
                    stream.close()

        error = parser.error
        if status == "timeout":
            error = "the session passed its time limit"
        elif status == "over_budget":
            error = f"the session cost ${parser.session_cost_usd:.4f}, over its ${budget.max_cost_usd:.4f} budget"
        elif not parser.ended:
            code = proc.returncode
            tail = scrub("\n".join(stderr))[0]
            if code == PODMAN_ERROR and events == 0:
                raise PodmanUnavailable(f"podman exec exited {code}: {tail[-500:]}")
            if code in NOT_RUNNABLE and events == 0:
                parser.fail(f"harness not runnable in the agent image (exit {code}); stderr:\n{tail}")
            else:
                parser.fail(f"{s.role.harness} exited {code} before its round ended; stderr:\n{tail}")
            error = parser.error
        if status is None:
            status = "error" if error else "ok"
        return RoundResult([message_item("user", message), *parser.items], parser.final_text,
                           parser.session_cost_usd, status, parser.session_id or s.harness_session_id,
                           scrub(error)[0] if error else None,
                           parser.stop if status == "ok" else None, parser.cut_replies)


def _pump(stream, put) -> None:
    try:
        for line in stream:
            put(line)
    except (OSError, ValueError):  # the stream was closed under us
        pass
    finally:
        put(_EOF)


def _event(line: str) -> dict | None:
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _end(proc: subprocess.Popen, grace: float) -> None:
    """Wait up to ``grace`` seconds for the exec process to exit, then terminate (and if need be kill) it."""
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
