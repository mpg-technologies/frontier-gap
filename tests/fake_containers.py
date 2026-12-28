"""A fake container layer for round tests: `exec` runs tests/fixtures/fake_harness.py as a real subprocess, so
streaming, timeouts and kills are real; no Podman or network needed. Plus line builders in the recorded shapes."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Callable

from fg.harness.types import ContainerSpec

FAKE_HARNESS = Path(__file__).parent / "fixtures" / "fake_harness.py"
Script = Callable[[str, list[str], str], list[dict]]


def message_of(argv: list[str]) -> str:
    """The message in an adapter's argv: right after -p for Claude Code, last for Pi and Codex."""
    return argv[argv.index("-p") + 1] if argv[0] == "claude" else argv[-1]


class FakeContainers:
    def __init__(self, script: Script):
        self.script = script
        self.runs: list[str] = []
        self.running: dict[str, ContainerSpec] = {}
        self.started: list[ContainerSpec] = []
        self.removed: list[str] = []
        self.execs: list[tuple[str, list[str]]] = []
        self.procs: list[subprocess.Popen] = []

    def ensure_run(self, run_id: str) -> None:
        self.runs.append(run_id)

    def start(self, spec: ContainerSpec) -> None:
        self.running[spec.name] = spec
        self.started.append(spec)

    def exec(self, name: str, argv: list[str]) -> subprocess.Popen:
        self.execs.append((name, argv))
        spec = self.running.get(name) or next(sp for sp in reversed(self.started) if sp.name == name)
        mounts = {dest: host for host, dest in spec.mounts.items()}
        if name in self.running:
            steps = self.script(name, argv, message_of(argv))
        else:  # what `podman exec` does for a container that is gone
            steps = [{"stderr": f'Error: no container with name or ID "{name}" found'}, {"exit": 125}]
        # the script goes in the session's (test-owned) home folder, never the work folder
        path = Path(mounts["/home/agent"]) / ".fake" / f"script-{len(self.execs)}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(s) + "\n" for s in steps))
        proc = subprocess.Popen([sys.executable, str(FAKE_HARNESS), str(path), str(mounts["/work"])],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
        self.procs.append(proc)
        return proc

    def remove(self, name: str) -> None:
        self.removed.append(name)
        self.running.pop(name, None)

    def teardown_run(self, run_id: str) -> None:
        for name in [n for n in self.running if n.startswith(f"fg-{run_id}-")]:
            self.remove(name)

    def list_fg(self) -> list[str]:
        return [n for n in self.running if n.startswith("fg-")]


# -- line builders: events in the shapes recorded in tests/fixtures/harness -------------------------------------
# tools: [{"name": ..., "input": {...}, "output": "..."}]

def claude_lines(text: str, cost_total: float, sid: str, tools: list[dict] = (), is_error: bool = False) -> list[dict]:
    out: list[dict] = [{"type": "system", "subtype": "init", "session_id": sid, "tools": ["Bash", "Write"]}]
    for n, t in enumerate(tools):
        tid = f"toolu_{n}"
        out.append({"type": "assistant", "session_id": sid, "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": t["name"], "input": t.get("input", {})}]}})
        out.append({"type": "user", "session_id": sid, "message": {"role": "user", "content": [
            {"tool_use_id": tid, "type": "tool_result", "content": t.get("output", "")}]}})
    out.append({"type": "assistant", "session_id": sid,
                "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
    out.append({"type": "result", "subtype": "error_during_execution" if is_error else "success", "is_error": is_error,
                "result": text, "total_cost_usd": cost_total, "session_id": sid, "stop_reason": "end_turn"})
    return out


def pi_message(content: list[dict], cost: float, stop: str = "stop") -> dict:
    return {"type": "message_end", "message": {"role": "assistant", "content": content, "stopReason": stop,
                                               "usage": {"cost": {"total": cost}}}}


def pi_lines(text: str, cost: float, sid: str, tools: list[dict] = ()) -> list[dict]:
    """``cost`` is this round's cost, all on the final message."""
    out: list[dict] = [{"type": "session", "version": 3, "id": sid, "cwd": "/work"}, {"type": "agent_start"}]
    for n, t in enumerate(tools):
        cid = f"call-{n}"
        out.append(pi_message([{"type": "toolCall", "id": cid, "name": t["name"],
                                "arguments": t.get("input", {})}], 0.0, "toolUse"))
        out.append({"type": "message_end", "message": {"role": "toolResult", "toolCallId": cid, "toolName": t["name"],
                                                       "content": [{"type": "text", "text": t.get("output", "")}]}})
    out.append(pi_message([{"type": "text", "text": text}], cost))
    out += [{"type": "agent_end", "messages": []}, {"type": "agent_settled", "aborted": False}]
    return out


def codex_lines(text: str, usage: dict, tid: str, tools: list[dict] = ()) -> list[dict]:
    """``usage``: the running token totals for turn.completed; tools are shell commands ({"input": {"command"}})."""
    out: list[dict] = [{"type": "thread.started", "thread_id": tid}, {"type": "turn.started"}]
    for n, t in enumerate(tools):
        out.append({"type": "item.completed", "item": {
            "id": f"item_{n}", "type": "command_execution", "command": t.get("input", {}).get("command", ""),
            "aggregated_output": t.get("output", ""), "exit_code": 0, "status": "completed"}})
    out.append({"type": "item.completed", "item": {"id": "item_final", "type": "agent_message", "text": text,
                                                   "phase": "final_answer"}})
    out.append({"type": "turn.completed", "usage": usage})
    return out
