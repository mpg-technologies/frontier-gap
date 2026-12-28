"""The real harnesses in the real agent image against a stand-in provider: which reply limit they send, and what a reply
cut off at the limit leads to. No network and no cost. Skipped until the agent image is built (`python -m fg images build`)."""
import json
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import pytest

from fg import ROOT
from fg.eval.config import Budget, Price, Role, load_prices, read_env
from fg.eval.doctor import EFFORT_KEYS
from fg.eval.served import SESSION_FILES, json_values
from fg.eval.simuser import CONTINUE, Classification
from fg.eval.turnloop import LoopState, MaintainPolicy, drive
from fg.harness import images
from fg.harness.containers import Podman
from fg.harness.session import Harness
from fg.harness.types import RoundBudget, Session

CONNECTION = read_env(ROOT / ".env").get("FG_PODMAN_CONNECTION") or None


def _built() -> bool:
    try:
        return shutil.which("podman") is not None and images.image_exists("agent", CONNECTION)
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _built(), reason="needs Podman and the agent image: python -m fg images build")
PRICES = load_prices()
SERVER = Path(__file__).parent / "fixtures" / "harness" / "fake_provider.mjs"
QWEN = ("qwen/qwen4-35b-a3b", "morph/fp8")
OPUS = ("anthropic/claude-opus-5.5", "anthropic")
LONG = "word " * 24_000  # a second turn with about 24,000 tokens; one command-line argument holds 128 KB


class Offline(Podman):
    """An agent container without any network, in which the key proxy's name leads to the stand-in."""

    def _run(self, *args, **kw):
        if args[0] == "run":
            args = ("run", "--add-host", "keyproxy:127.0.0.1", "--sysctl", "net.ipv4.ip_unprivileged_port_start=0", *args[1:])
            i = args.index("--network")
            args = (*args[:i + 1], "none", *args[i + 2:])
        return super()._run(*args, **kw)


@pytest.fixture
def open_session(tmp_path):
    containers, names = Offline(CONNECTION, ROOT / ".env"), []

    def start(harness_name, route, *script, prices=PRICES):
        name = f"fg-offline-{tmp_path.name.replace('_', '-')[:40]}-{len(names)}"
        names.append(name)
        role = Role("fg-build-x", harness_name, route[0], Budget(None, None), route[1])
        s = Session("build", role, tmp_path / "home", tmp_path / "work", name, "offline")
        harness = Harness(containers, prices, images.image_tag("agent"))
        harness.start(s)
        shutil.copy(SERVER, s.home / "server.mjs")
        s.server = containers.exec(name, ["node", "/home/agent/server.mjs", json.dumps(script or [{}])])
        for _ in range(100):
            if (s.home / "ready").exists():
                return harness, s
            time.sleep(0.1)
        raise AssertionError("the stand-in did not start")
    yield start
    for name in names:
        containers._run("rm", "-f", "-t", "0", "--ignore", name, check=False)  # its idle process ignores a polite stop


def turn(harness, s, message="hi"):
    return harness.round(s, message, RoundBudget(time.time() + 60, None), lambda _id: None)


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def requests(s):
    return lines(s.home / "requests.jsonl")


@pytest.mark.parametrize("harness_name,route,limit", [
    ("pi", QWEN, 131072), ("pi", ("mistralai/mistral-5-flash", "mistral/zdr"), 262144),
    ("pi", ("deepseek/deepseek-v4.1-flash-1214", "deepinfra/fp8"), 393216),
    ("pi", ("meta/muse-glimmer-1.5", "deepinfra/fp4"), 8192),
    ("claude-code", OPUS, 128000), ("claude-code", QWEN, 128000)])
def test_the_limit_really_sent_on_both_turns(open_session, harness_name, route, limit):
    harness, s = open_session(harness_name, route)
    for message in ("hi", LONG):
        r = turn(harness, s, message)
        assert (r.status, r.stop, r.cut_replies) == ("ok", "end", 0), r.error
    assert [q["limit"] for q in requests(s)] == [limit, limit]
    if harness_name == "pi":
        assert requests(s)[1]["provider"] == {"only": [route[1]], "allow_fallbacks": False}


def test_pi_asks_for_less_when_the_context_has_no_room(open_session):
    small = {QWEN[0]: Price(1, 1, context_window=120_000, max_tokens=100_000)}
    harness, s = open_session("pi", QWEN, prices=small)
    turn(harness, s)
    turn(harness, s, LONG)
    first, second = (q["limit"] for q in requests(s))
    assert first == 100_000 and 32_000 < second < 120_000 - 24_000 * 1.15


def drive_change(harness, s):
    st = LoopState("CR5", 0.0, "Make the change.")

    outcome = drive(harness, s, st, MaintainPolicy(), Budget(2, None), lambda *_: Classification([]), lambda _: None,
                    lambda *_: None, {})
    return outcome, st


def test_pi_is_asked_to_continue_after_a_cut_off(open_session):
    harness, s = open_session("pi", QWEN, {"stop": "length", "text": "half", "output": 131072}, {})
    outcome, st = drive_change(harness, s)
    assert (outcome, st.continues, st.cut_replies, st.rounds) == ("done", 1, 1, 2)
    assert CONTINUE in requests(s)[-1]["last"] and len(requests(s)) == 2


def test_pi_goes_on_by_itself_when_a_tool_call_had_started(open_session):
    """It does not run the half-written command, and asks the model for the whole one."""
    harness, s = open_session("pi", QWEN, {"stop": "length", "tool": "touch /work/ran", "output": 131072}, {})
    outcome, st = drive_change(harness, s)
    assert (outcome, st.continues, st.cut_replies, st.rounds) == ("done", 0, 1, 1)
    assert not (s.work / "ran").exists() and "not executed" in requests(s)[-1]["last"]


@pytest.mark.parametrize("status,message", [(429, "rate limited"), (500, "boom"), (400, "maximum context length is 9 tokens")])
def test_pi_gets_past_a_failed_request_by_itself(open_session, status, message):
    harness, s = open_session("pi", QWEN, {}, {"status": status, "message": message}, {})
    assert turn(harness, s).status == "ok"
    r = turn(harness, s, LONG)
    assert (r.status, r.stop, r.final_text) == ("ok", "end", "done"), r.error


def test_pi_reports_a_request_that_keeps_failing(open_session):
    harness, s = open_session("pi", QWEN, {"status": 402, "message": "requires more credits"})
    r = turn(harness, s)
    assert r.status == "error" and "requires more credits" in r.error


def test_pi_records_its_reasoning_level_and_who_served_it(open_session):
    """What `fg doctor --deep` and the provider record read from the session file."""
    harness, s = open_session("pi", QWEN)
    s.role = replace(s.role, reasoning_effort="high")
    turn(harness, s)
    text = "".join(p.read_text() for p in (s.home / SESSION_FILES["pi"][0]).rglob("*.jsonl"))
    found = {k: {v for line in text.splitlines() for v in json_values(line, k)} for k in (EFFORT_KEYS["pi"], SESSION_FILES["pi"][1])}
    assert found == {"thinkingLevel": {"high"}, "responseId": {"gen-1-x1"}}


CUT = {"stop": "max_tokens", "text": "half", "output": 128000}


def test_claude_code_recovers_first(open_session):
    harness, s = open_session("claude-code", QWEN, CUT, {})
    outcome, st = drive_change(harness, s)
    assert (outcome, st.continues, st.cut_replies, st.rounds) == ("done", 0, 1, 1)


def test_claude_code_is_asked_to_continue_once_its_recoveries_are_spent(open_session):
    harness, s = open_session("claude-code", QWEN, CUT, CUT, CUT, CUT, {})
    outcome, st = drive_change(harness, s)
    assert (outcome, st.continues, st.cut_replies, st.rounds) == ("done", 1, 4, 2)
    assert CONTINUE in requests(s)[-1]["last"]


def test_claude_code_full_context_is_not_a_length_cut_off(open_session):
    harness, s = open_session("claude-code", QWEN, {"stop": "model_context_window_exceeded", "text": "half"})
    r = turn(harness, s)
    assert (r.status, r.stop, r.cut_replies) == ("ok", "context", 0), r.error
