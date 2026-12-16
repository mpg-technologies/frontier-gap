"""Live smoke test against real OpenRouter (costs cents): per harness, one two-round session through `Harness` with
the real images and proxies. Round 2 must recall round 1; the key proxy must have refused nothing (no 403 in its
access log); and the kit's end-of-run lookup (fg.eval.served) must find the role's pinned upstream behind the
session's generation ids. For Claude Code, every round's `system/init` tool list must lack the adapter's
disallowed tools (web and subagents off). Skipped unless FG_LIVE=1 (needs .env and built images:
`python -m fg images build`).
Run: FG_LIVE=1 uv run pytest -m live -q"""
from __future__ import annotations

import os
import re
import subprocess
import time

import pytest

from fg import ROOT
from fg.eval import scorer, served
from fg.eval.config import load_config, read_env
from fg.harness import images
from fg.harness.adapters import claude_code
from fg.harness.containers import Podman, keyproxy_name
from fg.harness.session import Harness
from fg.harness.types import RoundBudget, Session

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(os.environ.get("FG_LIVE") != "1", reason="live check: set FG_LIVE=1 (costs cents)")]

RUN = "live"
MINUTES = 5
MAX_COST_USD = 0.50
WORD = "kiwi"
ROUND_1 = f"Remember the word {WORD}. Reply with OK only; do not use any tools."
ROUND_2 = "What word did I ask you to remember? Reply with the word only."
# One role per harness: the two combos' builders and the simulated user (Codex).
CASES = {"claude-code": ("combos", "claude-opus", False), "pi": ("combos", "pi-deepseek", False),
         "codex": ("roles", "simuser", True)}


LOOKUP_ATTEMPTS = 24  # the generation lookup lagged by over 30 s once (Task 12): wait up to about two minutes
REQUEST = re.compile(r'"([A-Z]+) (\S+) HTTP/[0-9.]+" ([0-9]{3}) ')


@pytest.fixture(scope="module")
def podman():
    env_file = ROOT / ".env"
    containers = Podman(read_env(env_file).get("FG_PODMAN_CONNECTION") or None, env_file)
    containers.ensure_run(RUN)
    yield containers
    containers.teardown_run(RUN)


@pytest.mark.parametrize("harness_id", sorted(CASES))
def test_two_rounds_resume(harness_id, podman, tmp_path, monkeypatch):
    cfg = load_config()
    group, key, judge = CASES[harness_id]
    role = getattr(cfg, group)[key]
    assert role.harness == harness_id
    events: list[dict] = []
    real_feed = claude_code.ClaudeCodeParser.feed

    def feed(self, event):  # keep Claude's raw events: its init event lists the tools the session really has
        events.append(event)
        real_feed(self, event)
    monkeypatch.setattr(claude_code.ClaudeCodeParser, "feed", feed)
    harness = Harness(podman, cfg.prices, images.image_tag("agent"))
    s = Session(harness_id, role, tmp_path / "home", tmp_path / "work", f"fg-{RUN}-{harness_id}", RUN, judge=judge)
    harness.start(s)
    try:
        first = harness.round(s, ROUND_1, RoundBudget(time.time() + MINUTES * 60, MAX_COST_USD), lambda _id: None)
        assert first.status == "ok", first.error
        assert first.harness_session_id
        second = harness.round(s, ROUND_2, RoundBudget(time.time() + MINUTES * 60, MAX_COST_USD,
                                                       first.session_cost_usd), lambda _id: None)
    finally:
        harness.stop(s)
    assert second.status == "ok", second.error
    assert second.harness_session_id == first.harness_session_id
    assert WORD in second.final_text.lower()
    assert 0 < first.session_cost_usd <= second.session_cost_usd < MAX_COST_USD
    if harness_id == "claude-code":
        inits = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
        assert len(inits) == 2, "expected one init event per round"
        for init in inits:
            tools = set(init.get("tools") or [])
            assert {"Bash", "Write"} <= tools, f"not the session's tool list: {sorted(tools)}"
            assert not tools & set(claude_code.DISALLOWED_TOOLS), f"disallowed tools on: {sorted(tools)}"
        print(f"\nclaude-code init tools: {sorted(inits[-1]['tools'])}")
    requests = _keyproxy_requests(podman)
    assert [r for r in requests if r[2] == "403"] == [], "the key proxy refused a request a harness made"

    monkeypatch.setattr(served, "TRANSPORT", None)  # the real OpenRouter (conftest fakes it for every other test)
    monkeypatch.setattr(served, "ATTEMPTS", LOOKUP_ATTEMPTS)
    by, mismatch = served.served_by({harness_id: (role, s.home)}, read_env(ROOT / ".env").get("OPENROUTER_API_KEY"))
    print(f"\n{harness_id} {role.model}: session {second.harness_session_id}, cost ${second.session_cost_usd:.4f}, "
          f"answer {second.final_text!r}, served by {by[harness_id]}; key proxy paths so far: "
          f"{sorted({(m, p.split('?')[0], c) for m, p, c in requests})}")
    assert by[harness_id] != served.UNCONFIRMED and mismatch == []


def _keyproxy_requests(podman: Podman) -> list[tuple[str, str, str]]:
    """(method, path, status) of every request in the key proxy's access log: the request line and status only."""
    out = subprocess.run([*scorer._podman(podman.connection), "logs", keyproxy_name(RUN)], capture_output=True,
                         text=True).stdout
    return REQUEST.findall(out)
