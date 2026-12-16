import json

import httpx
import pytest

from fg.eval import served
from fg.eval.config import Budget, Role

KEY = "sk-or-v1-servedtestkey0123456789"
PI = Role("pi-deepseek", "pi", "deepseek/deepseek-v4.1-flash-1017", Budget(None, None), "deepinfra/fp8")
CODEX = Role("simuser", "codex", "openai/gpt-6.2-sol", Budget(None, None), "openai")
CLAUDE = Role("claude-opus", "claude-code", "anthropic/claude-opus-5.5", Budget(None, None), "anthropic")


def write_jsonl(path, objs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(o) + "\n" for o in objs))


def pi_home(tmp_path, *ids):
    home = tmp_path / "pi"
    write_jsonl(home / ".pi" / "sessions" / "s.jsonl",
                [{"type": "session", "id": "x"}] +
                [{"type": "message", "message": {"role": "assistant", "responseId": i}} for i in ids] +
                [{"type": "message", "message": {"role": "user", "content": "gen-1-notAnIdKey"}}])
    return home


def test_generation_ids_per_harness(tmp_path):
    assert served.generation_ids(pi_home(tmp_path, "gen-1-a", "gen-2-b", "gen-1-a"), "pi") == ["gen-1-a", "gen-2-b"]
    codex = tmp_path / "codex"
    write_jsonl(codex / ".codex" / "sessions" / "2026" / "12" / "15" / "rollout-x.jsonl",
                [{"type": "token_usage_record", "payload": {"response_id": "gen-3-c"}},
                 {"type": "response_item", "payload": {"text": "gen-9-printedByTheAgent"}}])
    assert served.generation_ids(codex, "codex") == ["gen-3-c"]
    claude = tmp_path / "claude"
    write_jsonl(claude / ".claude" / "projects" / "-work" / "t.jsonl",
                [{"type": "assistant", "requestId": "gen-4-d", "message": {"id": "msg_1"}},
                 {"type": "user", "requestId": "not-a-gen-id"}])
    assert served.generation_ids(claude, "claude-code") == ["gen-4-d"]
    assert served.generation_ids(tmp_path / "empty", "pi") == []
    assert served.generation_ids(codex, "opencode") == []


def test_sample_keeps_first_middle_last():
    ids = [f"gen-{i}-x" for i in range(10)]
    assert served.sample(ids) == ["gen-0-x", "gen-4-x", "gen-9-x"]
    assert served.sample(ids[:2]) == ids[:2]


def test_matches_pin():
    assert served.matches("deepinfra/fp8", "DeepInfra") and served.matches("openai", "OpenAI")
    assert served.matches("google-vertex/global", "Google Vertex")
    assert not served.matches("deepinfra/fp8", "Sail Research")
    assert served.matches(None, "Anything")


@pytest.fixture
def lookups(monkeypatch):
    """A fake OpenRouter: ``answers[id]`` is a list of provider names (None: not found yet), one per attempt."""
    answers: dict[str, list] = {}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        queue = answers.get(request.url.params["id"]) or [None]
        name = queue.pop(0) if len(queue) > 1 else queue[0]
        if name is None:
            return httpx.Response(404, json={"error": {"message": "Generation not found", "code": 404}})
        if isinstance(name, Exception):
            raise name
        return httpx.Response(200, json={"data": {"id": request.url.params["id"], "provider_name": name}})
    monkeypatch.setattr(served, "TRANSPORT", httpx.MockTransport(handler))
    return answers, seen


def test_served_by_records_providers_and_mismatch(tmp_path, lookups):
    answers, seen = lookups
    answers.update({"gen-1-a": [None, "DeepInfra"], "gen-2-b": ["Sail Research"], "gen-3-c": ["OpenAI"]})
    codex = tmp_path / "codex"
    write_jsonl(codex / ".codex" / "sessions" / "r.jsonl", [{"payload": {"response_id": "gen-3-c"}}])
    sleeps = []
    result, mismatch = served.served_by({"build": (PI, pi_home(tmp_path, "gen-1-a", "gen-2-b")),
                                         "simuser-build": (CODEX, codex),
                                         "review": (CODEX, tmp_path / "nothing")}, KEY, sleep=sleeps.append)
    assert result == {"build": ["DeepInfra", "Sail Research"], "simuser-build": ["OpenAI"],
                      "review": served.UNCONFIRMED}
    assert mismatch == ["build"]
    assert sleeps == [served.WAIT_S]  # gen-1-a was not found on the first attempt
    assert all(r.headers["Authorization"] == f"Bearer {KEY}" for r in seen)
    assert all(str(r.url).startswith(served.GENERATION_URL) for r in seen)


def test_served_by_samples_at_most_three_ids(tmp_path, lookups):
    answers, seen = lookups
    ids = [f"gen-{i}-x" for i in range(8)]
    answers.update({i: ["DeepInfra"] for i in ids})
    result, _ = served.served_by({"build": (PI, pi_home(tmp_path, *ids))}, KEY, sleep=lambda s: None)
    assert result == {"build": ["DeepInfra"]} and len(seen) == 3


def test_failed_lookup_is_unconfirmed_and_never_carries_the_key(tmp_path, lookups):
    answers, seen = lookups
    answers.update({"gen-1-a": [httpx.ConnectError(f"refused, Authorization: Bearer {KEY}")] * 2})
    result, mismatch = served.served_by({"build": (PI, pi_home(tmp_path, "gen-1-a"))}, KEY, sleep=lambda s: None)
    assert result == {"build": served.UNCONFIRMED} and mismatch == []
    assert len(seen) == served.ATTEMPTS
    assert KEY not in json.dumps([result, mismatch])


def test_no_key_no_lookups(tmp_path, lookups):
    _, seen = lookups
    result, _ = served.served_by({"build": (PI, pi_home(tmp_path, "gen-1-a"))}, None, sleep=lambda s: None)
    assert result == {"build": served.UNCONFIRMED} and seen == []
