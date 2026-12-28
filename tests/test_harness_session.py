"""Harness.start / round / stop against FakeContainers: a real subprocess replays scripted JSON lines."""
import itertools
import json
import time

import pytest

from fg.eval.config import Budget, Role, load_prices
from fg.harness.containers import AGENT_ENV_BUILD, PodmanUnavailable, build_network, judge_network
from fg.harness.session import Harness
from fg.harness.types import RoundBudget, Session
from tests.fake_containers import FakeContainers, claude_lines, codex_lines, pi_lines

PRICES = load_prices()
ROLES = {
    "claude-code": Role("fg-build-claude-opus", "claude-code", "anthropic/claude-opus-5.5", Budget(90, 15), "anthropic"),
    "pi": Role("fg-build-pi-deepseek", "pi", "deepseek/deepseek-v4.1-flash-1017", Budget(90, 15), "deepinfra/fp8"),
    "codex": Role("fg-simuser", "codex", "openai/gpt-6.2-sol", Budget(None, 2), "openai", "medium"),
}
TOOLS = [{"name": "Write", "input": {"file_path": "/work/hello.txt"}, "output": "ok"}]
OPEN = RoundBudget(deadline=None, max_cost_usd=None)


def setup(tmp_path, harness, script, judge=False):
    fake = FakeContainers(script)
    h = Harness(fake, PRICES, "fg-agent:test")
    s = Session("build", ROLES[harness], tmp_path / "home", tmp_path / "work", "fg-r1-build", "r1", judge=judge)
    h.start(s)
    return fake, h, s


def lines(events, gap=0.0):
    out = []
    for e in events:
        out.append({"line": e})
        if gap:
            out.append({"sleep": gap})
    return out


def run(h, s, message="Build it.", budget=OPEN):
    ids: list[str] = []
    return h.round(s, message, budget, ids.append), ids


ROUND = {
    "claude-code": lambda: claude_lines("DONE", 0.25, "sid-c", TOOLS),
    "pi": lambda: pi_lines("DONE", 0.25, "sid-p", TOOLS),
    "codex": lambda: codex_lines("DONE", {"input_tokens": 100_000, "output_tokens": 5_000}, "sid-x",
                                 [{"input": {"command": "touch hello.txt"}, "output": ""}]),
}


@pytest.mark.parametrize("harness", sorted(ROUND))
def test_round_ok_returns_items_text_cost_and_id(tmp_path, harness):
    fake, h, s = setup(tmp_path, harness, lambda name, argv, msg: lines(ROUND[harness]()))
    res, ids = run(h, s, "Build it.")
    assert res.status == "ok" and res.error is None
    assert res.items[0] == {"type": "message", "data": {"role": "user",
                                                        "content": [{"type": "output_text", "text": "Build it."}]}}
    types = [i["type"] for i in res.items]
    assert "function_call" in types and "function_call_output" in types
    assert res.final_text == "DONE"
    assert res.session_cost_usd == pytest.approx(0.25 if harness != "codex" else 0.1 * 2 + 0.005 * 10)
    sid = {"claude-code": "sid-c", "pi": "sid-p", "codex": "sid-x"}[harness]
    assert res.harness_session_id == sid and ids == [sid] and s.harness_session_id == sid
    assert fake.removed == []  # the container lives on for the next round


def test_second_round_resumes_and_adds_prior_cost(tmp_path):
    fake, h, s = setup(tmp_path, "pi", lambda name, argv, msg: lines(pi_lines(f"re: {msg}", 0.5, "sid-p")))
    first, _ = run(h, s, "one")
    second, ids = run(h, s, "two", RoundBudget(None, None, prior_cost_usd=first.session_cost_usd))
    assert fake.execs[0][1][-1] == "one" and "--session" not in fake.execs[0][1]
    assert fake.execs[1][1][-3:] == ["--session", "sid-p", "two"]
    assert second.final_text == "re: two" and second.session_cost_usd == pytest.approx(1.0)


def test_start_builds_the_container_spec(tmp_path):
    fake, h, s = setup(tmp_path, "codex", lambda *a: [])
    spec = fake.started[0]
    assert spec.name == "fg-r1-build" and spec.image == "fg-agent:test"
    assert spec.mounts == {s.home: "/home/agent", s.work: "/work"}
    assert spec.networks == [build_network("r1")]
    assert spec.env == {**AGENT_ENV_BUILD, "OPENROUTER_API_KEY": "dummy"}
    assert (s.home / ".codex" / "config.toml").is_file() and s.work.is_dir()


def test_pinned_packages_reach_the_builder_read_only(tmp_path):
    fake, h, s = setup(tmp_path, "codex", lambda *a: [])
    s.packages = tmp_path / "packages.txt"
    h.start(s)
    spec = fake.started[-1]
    assert spec.mounts[s.packages] == "/etc/fg/packages.txt:ro"
    assert spec.env["PIP_CONSTRAINT"] == spec.env["UV_CONSTRAINT"] == "/etc/fg/packages.txt"


def test_judge_session_joins_judge_network_without_proxy(tmp_path):
    fake, h, s = setup(tmp_path, "codex", lambda *a: [], judge=True)
    spec = fake.started[0]
    assert spec.networks == [judge_network("r1")]
    assert spec.env == {"OPENROUTER_API_KEY": "dummy"}


def test_hung_harness_times_out(tmp_path):
    """Review Focus 1: a harness that never exits ends at the deadline, and its container is removed."""
    fake, h, s = setup(tmp_path, "claude-code", lambda *a: [{"line": claude_lines("x", 0, "sid-c")[0]},
                                                            {"sleep": 30}])
    t0 = time.time()
    res, ids = run(h, s, budget=RoundBudget(deadline=t0 + 1, max_cost_usd=None))
    elapsed = time.time() - t0
    assert res.status == "timeout" and elapsed < 5
    assert fake.removed == ["fg-r1-build"]
    assert fake.procs[0].poll() is not None  # the exec process is gone too
    assert ids == ["sid-c"] and res.harness_session_id == "sid-c"


def test_deadline_already_passed_while_lines_flow(tmp_path):
    clock = itertools.count(0.0, 100.0)  # every reading is 100 s later than the last
    fake = FakeContainers(lambda *a: lines(pi_lines("DONE", 0.1, "sid-p")))
    h = Harness(fake, PRICES, "img", now=lambda: next(clock))
    s = Session("build", ROLES["pi"], tmp_path / "h", tmp_path / "w", "fg-r1-build", "r1")
    h.start(s)
    res, _ = run(h, s, budget=RoundBudget(deadline=50.0, max_cost_usd=None))
    assert res.status == "timeout" and fake.removed == ["fg-r1-build"]


def test_cost_over_budget_stops_mid_stream(tmp_path):
    def script(*a):
        return [{"line": {"type": "session", "id": "sid-p"}},
                {"line": pi_lines("one", 1.0, "sid-p")[2]}, {"sleep": 0.2},
                {"line": pi_lines("two", 2.0, "sid-p")[2]}, {"sleep": 10},
                {"line": pi_lines("three", 3.0, "sid-p")[2]}, {"line": {"type": "agent_settled"}}]
    fake, h, s = setup(tmp_path, "pi", script)
    t0 = time.time()
    res, _ = run(h, s, budget=RoundBudget(deadline=None, max_cost_usd=1.5))
    assert time.time() - t0 < 5
    assert res.status == "over_budget" and res.session_cost_usd == pytest.approx(3.0)
    texts = [i["data"]["content"][0]["text"] for i in res.items if i["type"] == "message"]
    assert texts == ["Build it.", "one", "two"]  # the third line was never parsed
    assert fake.removed == ["fg-r1-build"] and fake.procs[0].poll() is not None


def test_claude_usage_over_budget_before_result(tmp_path):
    """Claude's total arrives only with `result`; the usage estimate stops the round before that."""
    big = {"type": "assistant", "session_id": "sid-c", "message": {
        "id": "msg_1", "role": "assistant", "content": [{"type": "text", "text": "working"}],
        "usage": {"input_tokens": 100_000, "output_tokens": 50_000}}}  # 0.4 + 1.0 = $1.40 at opus prices
    fake, h, s = setup(tmp_path, "claude-code", lambda *a: [{"line": claude_lines("x", 0, "sid-c")[0]},
                                                            {"line": big}, {"sleep": 10},
                                                            *lines(claude_lines("DONE", 1.4, "sid-c")[1:])])
    t0 = time.time()
    res, _ = run(h, s, budget=RoundBudget(deadline=None, max_cost_usd=1.0))
    assert time.time() - t0 < 5
    assert res.status == "over_budget" and res.session_cost_usd == pytest.approx(1.4)
    assert fake.removed == ["fg-r1-build"]


def test_exception_during_round_removes_the_container(tmp_path):
    """Ctrl-C or a failing callback: nothing would bound the harness any more, so its container goes."""
    fake, h, s = setup(tmp_path, "pi", lambda *a: [{"line": {"type": "session", "id": "sid-p"}}, {"sleep": 30}])

    def boom(sid):
        raise RuntimeError("state write failed")
    t0 = time.time()
    with pytest.raises(RuntimeError, match="state write failed"):
        h.round(s, "hi", OPEN, boom)
    assert time.time() - t0 < 5
    assert fake.removed == ["fg-r1-build"] and fake.procs[0].poll() is not None


@pytest.mark.parametrize("code", [126, 127])
def test_harness_not_runnable_is_error(tmp_path, code):
    fake, h, s = setup(tmp_path, "pi", lambda *a: [{"stderr": "exec: pi: not found"}, {"exit": code}])
    res, _ = run(h, s)
    assert res.status == "error" and f"harness not runnable in the agent image (exit {code})" in res.error


def test_over_budget_counts_prior_cost(tmp_path):
    fake, h, s = setup(tmp_path, "pi", lambda *a: lines(pi_lines("DONE", 0.5, "sid-p")))
    res, _ = run(h, s, budget=RoundBudget(deadline=None, max_cost_usd=2.0, prior_cost_usd=1.8))
    assert res.status == "over_budget" and res.session_cost_usd == pytest.approx(2.3)


def test_exit_without_end_is_error_with_stderr_scrubbed(tmp_path):
    def script(*a):
        return [{"line": claude_lines("x", 0, "sid-c")[0]},
                *({"stderr": f"noise {n}"} for n in range(30)),
                {"stderr": "auth failed for sk-or-v1-x"}, {"exit": 1}]
    fake, h, s = setup(tmp_path, "claude-code", script)
    res, _ = run(h, s)
    assert res.status == "error"
    assert "[REDACTED]" in res.error and "sk-or" not in res.error
    assert "noise 29" in res.error and "noise 5" not in res.error  # the last 20 stderr lines
    assert "exit 1" in res.error or "exited 1" in res.error
    assert res.items[-1] == {"type": "error", "data": {"message": res.error}}
    assert fake.removed == []


def test_harness_reported_error_is_error(tmp_path):
    fake, h, s = setup(tmp_path, "claude-code", lambda *a: lines(claude_lines("API Error: 500", 0.1, "sid-c",
                                                                              is_error=True)))
    res, _ = run(h, s)
    assert res.status == "error" and "API Error: 500" in res.error
    assert res.session_cost_usd == pytest.approx(0.1)


def test_session_id_reported_before_round_ends(tmp_path):
    fake, h, s = setup(tmp_path, "codex", lambda *a: [{"line": {"type": "thread.started", "thread_id": "sid-x"}},
                                                      {"sleep": 1.0},
                                                      *lines(codex_lines("DONE", {}, "sid-x")[1:])])
    seen = []
    res = h.round(s, "hi", OPEN, lambda sid: seen.append((sid, fake.procs[0].poll())))
    assert seen == [("sid-x", None)]  # reported while the harness was still running
    assert res.status == "ok"


def test_non_json_lines_are_ignored(tmp_path):
    fake, h, s = setup(tmp_path, "pi", lambda *a: [{"raw": "Reading additional input from stdin..."}, {"raw": "[1, 2]"},
                                                   *lines(pi_lines("DONE", 0.1, "sid-p"))])
    res, _ = run(h, s)
    assert res.status == "ok" and res.final_text == "DONE"


def test_writes_land_in_work_folder(tmp_path):
    fake, h, s = setup(tmp_path, "claude-code", lambda name, argv, msg: [
        {"write": "hello.txt", "text": "kiwi\n"}, *lines(claude_lines("DONE", 0.1, "sid-c"))])
    res, _ = run(h, s)
    assert res.status == "ok"
    assert (s.work / "hello.txt").read_text() == "kiwi\n"


def test_podman_unavailable_propagates(tmp_path):
    fake, h, s = setup(tmp_path, "pi", lambda *a: [])

    def broken(name, argv):
        raise PodmanUnavailable("podman not runnable")
    fake.exec = broken
    with pytest.raises(PodmanUnavailable):
        run(h, s)


def test_missing_container_is_podman_unavailable(tmp_path):
    """`podman exec` exiting 125 with no output: the container or podman is gone (infrastructure, resumable)."""
    fake, h, s = setup(tmp_path, "pi", lambda *a: [])
    fake.remove(s.container)
    with pytest.raises(PodmanUnavailable, match="125"):
        run(h, s)


def test_stop_removes_the_container(tmp_path):
    fake, h, s = setup(tmp_path, "pi", lambda *a: [])
    h.stop(s)
    assert fake.removed == ["fg-r1-build"]


def test_items_are_json_serialisable(tmp_path):
    fake, h, s = setup(tmp_path, "claude-code", lambda *a: lines(claude_lines("DONE", 0.1, "sid-c", TOOLS)))
    res, _ = run(h, s)
    json.dumps(res.items)


def test_pi_is_left_to_retry_after_a_failed_request(tmp_path):
    """Pi ends the failed attempt with ``agent_end`` and goes on: only ``agent_settled`` ends the round."""
    failed = {"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "error",
                                                 "errorMessage": "429: rate limited", "usage": {"cost": {"total": 0}}}}
    first, *rest = pi_lines("DONE", 0.1, "sid-p")
    fake, h, s = setup(tmp_path, "pi", lambda *a: [{"line": first}, {"line": failed}, {"line": {"type": "agent_end"}},
                                                   {"sleep": 0.3}, *lines(rest)])
    res, _ = run(h, s)
    assert (res.status, res.final_text, res.error) == ("ok", "DONE", None)
    assert any(i["type"] == "error" and "429" in i["data"]["message"] for i in res.items)
