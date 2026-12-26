"""Adapters: command lines, configs, and parsing of the recorded JSON lines (tests/fixtures/harness)."""
import json
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest

from fg.eval.config import Budget, Price, Role, load_prices
from fg.harness.adapters import ADAPTERS
from fg.harness.types import Session

FIXTURES = Path(__file__).parent / "fixtures" / "harness"
PRICES = load_prices()
ROLES = {
    "claude-code": Role("fg-build-claude-opus", "claude-code", "anthropic/claude-opus-5.5", Budget(90, 15), "anthropic"),
    "pi": Role("fg-build-pi-deepseek", "pi", "deepseek/deepseek-v4.1-flash-1017", Budget(90, 15), "deepinfra/fp8"),
    "codex": Role("fg-simuser", "codex", "openai/gpt-6.2-sol", Budget(None, 2), "openai", "medium"),
}
FILES = {"claude-code": "claude_code.jsonl", "pi": "pi.jsonl", "codex": "codex.jsonl"}


def rounds(harness: str) -> list[list[dict]]:
    """The recording split on its `fg_fixture` marker lines: one list of events per round."""
    out: list[list[dict]] = []
    for line in (FIXTURES / FILES[harness]).read_text().splitlines():
        obj = json.loads(line)
        if "fg_fixture" in obj:
            out.append([])
        else:
            out[-1].append(obj)
    return out


def parse(harness: str, events: list[dict], prior: float = 0.0):
    p = ADAPTERS[harness].parser(prior, PRICES, ROLES[harness].model)
    for e in events:
        p.feed(e)
    return p


def session(tmp_path, harness, sid=None) -> Session:
    return Session("build", ROLES[harness], tmp_path / "home", tmp_path / "work", "fg-r1-build", "r1",
                   harness_session_id=sid)


@pytest.mark.parametrize("harness", sorted(ADAPTERS))
def test_recorded_round_one(harness):
    p = parse(harness, rounds(harness)[0])
    assert p.session_id
    assert any(i["type"] == "function_call" for i in p.items)
    assert any(i["type"] == "function_call_output" for i in p.items)
    assert "DONE" in p.final_text
    assert p.session_cost_usd > 0
    assert p.ended and p.error is None


@pytest.mark.parametrize("harness", sorted(ADAPTERS))
def test_recorded_round_two_resumes(harness):
    r1, r2 = rounds(harness)
    p1 = parse(harness, r1)
    p2 = parse(harness, r2, prior=p1.session_cost_usd)
    assert p2.session_id == p1.session_id
    assert "kiwi" in p2.final_text
    assert p2.ended and p2.error is None
    assert p2.session_cost_usd >= p1.session_cost_usd


@pytest.mark.parametrize("harness", sorted(ADAPTERS))
def test_items_have_the_transcript_shape(harness):
    p = parse(harness, rounds(harness)[0])
    for item in p.items:
        d = item["data"]
        if item["type"] == "message":
            assert d["role"] == "assistant" and d["content"][0]["type"] == "output_text"
        elif item["type"] == "function_call":
            assert d["name"] and d["call_id"] and isinstance(d["arguments"], str)
            json.loads(d["arguments"])
        elif item["type"] == "function_call_output":
            assert d["call_id"] and isinstance(d["output"], str)
        else:
            pytest.fail(f"unexpected item {item}")
    calls = {i["data"]["call_id"] for i in p.items if i["type"] == "function_call"}
    outputs = {i["data"]["call_id"] for i in p.items if i["type"] == "function_call_output"}
    assert calls == outputs


@pytest.mark.parametrize("harness", sorted(ADAPTERS))
def test_unknown_events_are_ignored(harness):
    p = ADAPTERS[harness].parser(0.0, PRICES, ROLES[harness].model)
    p.feed({"type": "something_new", "x": 1})
    p.feed({"no_type": True})
    assert p.items == [] and not p.ended and p.error is None


def test_claude_cost_is_running_total():
    r1, r2 = rounds("claude-code")
    assert parse("claude-code", r1, prior=0.05).session_cost_usd == pytest.approx(0.092001)
    assert parse("claude-code", r2, prior=0.092001).session_cost_usd == pytest.approx(0.0957154)


@pytest.mark.parametrize("harness", ["claude-code", "codex"])
def test_running_total_never_lowers_the_prior(harness):
    """A resume after a killed round: the stream's total may not cover what the kit already recorded."""
    assert parse(harness, rounds(harness)[1], prior=7.0).session_cost_usd == pytest.approx(7.0)


def test_claude_cost_estimated_from_usage_before_result():
    r1 = rounds("claude-code")[0]
    before_result = [e for e in r1 if e["type"] != "result"]
    # msg 1: 2 in, 17250 cache write, 16 out; msg 2: 2 in, 117 cache write, 17250 cache read, 5 out
    expected = (4 * 4 + 17367 * 5 + 17250 * 0.2 + 21 * 20) / 1e6
    p = parse("claude-code", before_result, prior=1.0)
    assert not p.ended and p.session_cost_usd == pytest.approx(1.0 + expected)
    p.feed(before_result[1])  # a message's usage repeats on its later events: counted once
    assert p.session_cost_usd == pytest.approx(1.0 + expected)
    p.feed(r1[-1])
    assert p.session_cost_usd == pytest.approx(1.0)  # max(prior, the result's running total 0.092001)


def test_claude_result_error_is_an_error():
    p = parse("claude-code", [{"type": "result", "is_error": True, "subtype": "error_during_execution",
                               "result": "API Error: 500", "total_cost_usd": 0.5, "session_id": "s"}])
    assert p.ended and "API Error: 500" in p.error
    assert p.items[-1] == {"type": "error", "data": {"message": p.error}}


def test_pi_cost_adds_prior():
    r1 = rounds("pi")[0]
    total = sum(e["message"]["usage"]["cost"]["total"] for e in r1
                if e["type"] == "message_end" and e["message"]["role"] == "assistant")
    assert total > 0
    assert parse("pi", r1, prior=1.0).session_cost_usd == pytest.approx(1.0 + total)


def test_pi_assistant_error_is_an_error():
    p = parse("pi", [{"type": "session", "id": "s"},
                     {"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "error",
                                                         "errorMessage": "429 rate limited",
                                                         "usage": {"cost": {"total": 0}}}},
                     {"type": "agent_end", "messages": []}])
    assert p.ended and "429 rate limited" in p.error


def test_codex_cost_priced_from_tokens():
    p = parse("codex", [{"type": "thread.started", "thread_id": "t"},
                        {"type": "turn.completed", "usage": {"input_tokens": 1_000_000, "cached_input_tokens": 200_000,
                                                             "output_tokens": 100_000}}], prior=0.5)
    assert p.session_cost_usd == pytest.approx(0.8 * 2 + 0.2 * 0.1 + 0.1 * 10)  # 2.62: the running total replaces the lower prior


def test_codex_cache_writes_priced_at_cache_write():
    p = parse("codex", [{"type": "turn.completed", "usage": {"input_tokens": 1_000_000, "cached_input_tokens": 200_000,
                                                             "cache_write_input_tokens": 300_000,
                                                             "output_tokens": 0}}])
    assert p.session_cost_usd == pytest.approx(0.5 * 2 + 0.2 * 0.1 + 0.3 * 2.5)


def test_codex_turn_failed_is_an_error():
    p = parse("codex", [{"type": "thread.started", "thread_id": "t"},
                        {"type": "error", "message": "stream disconnected"},
                        {"type": "turn.failed", "error": {"message": "stream disconnected"}}])
    assert p.ended and "stream disconnected" in p.error
    assert p.items[0]["type"] == "error"


def test_codex_error_then_completed_is_ok():
    """Codex reports transient errors (reconnects) as `error` events; a completed turn is still a success."""
    p = parse("codex", [{"type": "error", "message": "Reconnecting... 1/5"},
                        {"type": "item.completed", "item": {"id": "i", "type": "agent_message", "text": "hi"}},
                        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}])
    assert p.ended and p.error is None and p.final_text == "hi"


def test_codex_file_change_is_a_function_call():
    p = parse("codex", [{"type": "item.completed", "item": {"id": "item_3", "type": "file_change", "status": "completed",
                                                            "changes": [{"path": "/work/a.py", "kind": "add"}]}}])
    call, out = p.items
    assert call["type"] == "function_call" and call["data"]["name"] == "file_change"
    assert "/work/a.py" in call["data"]["arguments"] and call["data"]["call_id"] == "item_3"
    assert out["type"] == "function_call_output" and out["data"]["call_id"] == "item_3"


def test_argv_first_and_resume(tmp_path):
    msg = "Do the thing."
    c = ADAPTERS["claude-code"]
    first = c.argv(session(tmp_path, "claude-code"), msg)
    assert first[:3] == ["claude", "-p", msg]
    assert first[3:9] == ["--output-format", "stream-json", "--verbose", "--model", "anthropic/claude-opus-5.5",
                          "--permission-mode"]
    assert "--resume" not in first
    assert c.argv(session(tmp_path, "claude-code", "sid-1"), msg)[-2:] == ["--resume", "sid-1"]

    p = ADAPTERS["pi"]
    base = ["pi", "-p", "--mode", "json", "--provider", "openrouter", "--model", "deepseek/deepseek-v4.1-flash-1017",
            "--session-dir", "/home/agent/.pi/sessions"]
    assert p.argv(session(tmp_path, "pi"), msg) == [*base, msg]
    assert p.argv(session(tmp_path, "pi", "sid-2"), msg) == [*base, "--session", "sid-2", msg]

    x = ADAPTERS["codex"]
    assert x.argv(session(tmp_path, "codex"), msg) == ["codex", "exec", "--json", "--skip-git-repo-check", msg]
    assert x.argv(session(tmp_path, "codex", "tid-3"), msg) == \
        ["codex", "exec", "resume", "--json", "--skip-git-repo-check", "tid-3", msg]


@pytest.mark.parametrize("harness", sorted(ADAPTERS))
def test_argv_matches_the_recording(tmp_path, harness):
    """The recorded command lines, apart from the tool rules the recording left out on purpose."""
    markers = [json.loads(l)["fg_fixture"] for l in (FIXTURES / FILES[harness]).read_text().splitlines()
               if l.startswith('{"fg_fixture"')]
    sid = rounds(harness)[0][0].get("session_id") or rounds(harness)[0][0].get("id") \
        or rounds(harness)[0][0].get("thread_id")
    for m, s in zip(markers, (None, sid)):
        argv = ADAPTERS[harness].argv(session(tmp_path, harness, s), m["argv"][-1] if harness != "claude-code"
                                      else m["argv"][2])
        if "--disallowedTools" in argv:
            i = argv.index("--disallowedTools")
            argv = argv[:i] + argv[i + 2:]
        assert argv == m["argv"]


def test_claude_disallows_web_and_subagents(tmp_path):
    argv = ADAPTERS["claude-code"].argv(session(tmp_path, "claude-code"), "hi")
    tools = argv[argv.index("--disallowedTools") + 1].split(",")
    assert set(tools) == {"WebSearch", "WebFetch", "Task", "SendMessage", "ListAgents", "Workflow"}
    assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"


@pytest.mark.parametrize("harness", sorted(ADAPTERS))
def test_configs_hold_no_real_key(tmp_path, harness, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-REALKEY")
    a = ADAPTERS[harness]
    text = a.write_config(tmp_path, ROLES[harness], PRICES)
    env = a.env(ROLES[harness])
    on_disk = "".join(f.read_text() for f in tmp_path.rglob("*") if f.is_file())
    blob = text + on_disk + json.dumps(env)
    assert "dummy" in blob
    assert "sk-or" not in blob


def test_claude_env_points_at_key_proxy():
    env = ADAPTERS["claude-code"].env(ROLES["claude-code"])
    assert env["ANTHROPIC_BASE_URL"] == "http://keyproxy/api"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "dummy" and env["ANTHROPIC_API_KEY"] == ""
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1" and env["DISABLE_AUTOUPDATER"] == "1"


def test_pi_models_json_pins_provider(tmp_path):
    text = ADAPTERS["pi"].write_config(tmp_path, ROLES["pi"], PRICES)
    cfg = json.loads((tmp_path / ".pi" / "agent" / "models.json").read_text())
    assert json.loads(text) == cfg
    prov = cfg["providers"]["openrouter"]
    # Pi 0.73.1 sends openRouterRouting only when the base URL contains "openrouter.ai" (live check, Task 12):
    # with plain http://keyproxy/api/v1 the pin was dropped and another upstream served the calls.
    assert prov["baseUrl"] == "http://keyproxy/openrouter.ai/api/v1" and prov["apiKey"] == "dummy"
    assert prov["api"] == "openai-completions"
    (model,) = prov["models"]
    assert model["id"] == "deepseek/deepseek-v4.1-flash-1017"
    assert model["contextWindow"] == 1048576 and model["maxTokens"] == 393216
    assert model["cost"] == {"input": 0.098, "output": 0.294, "cacheRead": 0.00294, "cacheWrite": 0.098}
    assert model["compat"]["openRouterRouting"] == {"only": ["deepinfra/fp8"], "allow_fallbacks": False}
    assert ADAPTERS["pi"].env(ROLES["pi"]) == {"PI_OFFLINE": "1"}


def test_codex_config_sets_effort_and_no_web(tmp_path):
    text = ADAPTERS["codex"].write_config(tmp_path, ROLES["codex"], PRICES)
    assert (tmp_path / ".codex" / "config.toml").read_text() == text
    cfg = tomllib.loads(text)
    assert cfg["model"] == "openai/gpt-6.2-sol" and cfg["model_provider"] == "openrouter"
    assert cfg["model_reasoning_effort"] == "medium"
    assert cfg["web_search"] == "disabled"
    assert cfg["sandbox_mode"] == "danger-full-access" and cfg["approval_policy"] == "never"
    prov = cfg["model_providers"]["openrouter"]
    assert prov["base_url"] == "http://keyproxy/pin/openai/api/v1" and prov["wire_api"] == "responses"
    assert prov["env_key"] == "OPENROUTER_API_KEY"
    assert ADAPTERS["codex"].env(ROLES["codex"]) == {"OPENROUTER_API_KEY": "dummy"}


def test_reasoning_effort_reaches_every_round(tmp_path):
    for harness, flag in (("claude-code", "--effort"), ("pi", "--thinking")):
        for sid in (None, "sid-1"):
            s = session(tmp_path, harness, sid)
            assert flag not in ADAPTERS[harness].argv(s, "hi")
            s = replace(s, role=replace(s.role, reasoning_effort="high"))
            argv = ADAPTERS[harness].argv(s, "hi")
            assert argv[argv.index(flag) + 1] == "high"
    s = session(tmp_path, "pi")
    argv = ADAPTERS["pi"].argv(replace(s, role=replace(s.role, reasoning_effort="none")), "hi")
    assert argv[argv.index("--thinking") + 1] == "off"


def test_claude_open_model_is_pinned_and_keeps_background_calls_on_it():
    model = "deepseek/deepseek-v4.1-flash-1017"
    env = ADAPTERS["claude-code"].env(Role("fg-build-x", "claude-code", model, Budget(None, None), "deepinfra/fp8"))
    assert env["ANTHROPIC_BASE_URL"] == "http://keyproxy/pin/deepinfra/fp8/api"
    assert {env[f"ANTHROPIC_DEFAULT_{t}_MODEL"] for t in ("HAIKU", "SONNET", "OPUS")} == {model}
    assert not [k for k in ADAPTERS["claude-code"].env(ROLES["claude-code"]) if k.startswith("ANTHROPIC_DEFAULT")]


def test_claude_open_model_cost_priced_from_session_tokens():
    p = ADAPTERS["claude-code"].parser(0.01, {"m/x": Price(1.0, 2.0, cache_read=0.1)}, "m/x")
    p.feed({"type": "result", "result": "ok", "total_cost_usd": 99.0, "modelUsage": {"m/x": {
        "inputTokens": 100_000, "outputTokens": 10_000, "cacheReadInputTokens": 1_000_000}}})
    assert p.session_cost_usd == pytest.approx(0.1 + 0.02 + 0.1)


def test_codex_config_without_effort_leaves_the_default(tmp_path):
    role = Role("fg-build-x", "codex", "openai/gpt-6.2-sol", Budget(None, None), "openai")
    assert "model_reasoning_effort" not in tomllib.loads(ADAPTERS["codex"].write_config(tmp_path, role, PRICES))


def test_pi_cache_write_falls_back_to_input(tmp_path):
    prices = {"m": Price(1.0, 2.0, context_window=10, max_tokens=5)}
    role = Role("fg-build-p", "pi", "m", Budget(None, None), "prov")
    cfg = json.loads(ADAPTERS["pi"].write_config(tmp_path, role, prices))
    assert cfg["providers"]["openrouter"]["models"][0]["cost"] == \
        {"input": 1.0, "output": 2.0, "cacheRead": 1.0, "cacheWrite": 1.0}
