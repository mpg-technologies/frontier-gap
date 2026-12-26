"""Which upstream served each session: OpenRouter's generation lookup on the generation ids the harnesses keep in
their own session files. Runs from the host at the end of a run (the lookup lags generations by up to minutes),
with the key from .env in the request header only: never logged, never in an error or a record."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable

import httpx

from fg.eval.config import Role

GENERATION_URL = "https://openrouter.ai/api/v1/generation"
UNCONFIRMED = "unconfirmed"
SAMPLE = 3  # generation ids looked up per session
ATTEMPTS = 4
WAIT_S = 5.0  # between attempts on one id
TIMEOUT_S = 20.0
TRANSPORT: httpx.BaseTransport | None = None  # tests put a fake here
GEN_ID = re.compile(r"gen-[0-9]+-[A-Za-z0-9]+")
# Where each harness keeps OpenRouter's generation ids (checked on live sessions, Task 12): the folder under the
# session's home and the JSON key holding the id.
SESSION_FILES = {"claude-code": (".claude/projects", "requestId"),  # transcript, assistant lines
                 "codex": (".codex/sessions", "response_id"),       # rollout, token_usage_record payload
                 "pi": (".pi/sessions", "responseId")}              # session file, assistant message


def generation_ids(home: Path, harness: str) -> list[str]:
    """The session's generation ids, in file order (first seen), from its harness's own session files."""
    if harness not in SESSION_FILES:
        return []
    folder, key = SESSION_FILES[harness]
    ids: dict[str, None] = {}
    for path in sorted((home / folder).rglob("*.jsonl")) if (home / folder).is_dir() else []:
        for line in path.read_text(errors="replace").splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            for value in _values(obj, key):
                if isinstance(value, str) and GEN_ID.fullmatch(value):
                    ids.setdefault(value)
    return list(ids)


def _values(obj, key: str):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            else:
                yield from _values(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from _values(v, key)


def json_values(line: str, key: str) -> list:
    """Every value stored under ``key`` in one line of a session file."""
    try:
        return list(_values(json.loads(line), key))
    except ValueError:
        return []


def sample(ids: list[str], k: int = SAMPLE) -> list[str]:
    """First, last and evenly spaced ids between (a session's upstream could change part-way)."""
    if len(ids) <= k:
        return ids
    return [ids[round(i * (len(ids) - 1) / (k - 1))] for i in range(k)]


def _provider(client: httpx.Client, gen_id: str, key: str, sleep: Callable[[float], None]) -> str | None:
    for attempt in range(ATTEMPTS):
        if attempt:
            sleep(WAIT_S)
        try:
            r = client.get(GENERATION_URL, params={"id": gen_id}, headers={"Authorization": f"Bearer {key}"})
            name = ((r.json() or {}).get("data") or {}).get("provider_name") if r.status_code == 200 else None
        except Exception:  # network or body error: the exception may quote the request, so none of it is kept
            name = None
        if name:
            return str(name)
    return None


def matches(pin: str | None, provider_name: str) -> bool:
    """A served name against a pin: deepinfra/fp8 ~ DeepInfra, google-vertex/global ~ Google Vertex."""
    if not pin:
        return True
    norm = lambda s: re.sub(r"[\s_-]", "", s).lower()  # noqa: E731
    return norm(pin.split("/")[0]) == norm(provider_name)


def served_by(sessions: dict[str, tuple[Role, Path]], key: str | None,
              sleep: Callable[[float], None] = time.sleep) -> tuple[dict[str, list[str] | str], list[str]]:
    """Report observed OpenRouter providers, or the configured route for other backends.

    OpenRouter sessions without lookup evidence are "unconfirmed".
    """
    served: dict[str, list[str] | str] = {}
    mismatch: list[str] = []
    with httpx.Client(transport=TRANSPORT, timeout=TIMEOUT_S) as client:
        for name, (role, home) in sorted(sessions.items()):
            if role.backend != "openrouter":
                served[name] = f"configured:{role.backend}"
                continue
            ids = sample(generation_ids(home, role.harness)) if key else []
            names = sorted({p for p in (_provider(client, i, key, sleep) for i in ids) if p})
            served[name] = names or UNCONFIRMED
            if any(not matches(role.provider, p) for p in names):
                mismatch.append(name)
    return served, mismatch
