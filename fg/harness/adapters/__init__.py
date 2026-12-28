"""Harness adapters: each builds its harness's command line, env and config files, and parses its JSON lines into
the kit's normalised items (fg.harness.types). Parsers ignore event types they do not know."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from fg.eval.config import Price, Role
from fg.harness.types import Session, error_item

DUMMY_KEY = "dummy"  # the agent container's only key; the key proxy adds the real one
KEYPROXY = "http://keyproxy/api"


def backend_url(role: Role, *, openrouter: str = KEYPROXY + "/v1") -> str:
    """The API root a harness can reach from its internal network."""
    if role.backend == "openrouter":
        return openrouter
    return f"http://keyproxy/backends/{role.backend}/v1"


def pinned_url(role: Role) -> str:
    """``backend_url`` for a harness that cannot send OpenRouter's provider pin itself: the key proxy adds the pin
    named in this URL, with fallbacks off."""
    if role.backend == "openrouter" and role.provider:
        return KEYPROXY.replace("/api", f"/pin/{role.provider}/api") + "/v1"
    return backend_url(role)


class Parser:
    """State of one round's stream. ``session_cost_usd`` is the session's cost so far (this round included)."""

    def __init__(self, prior_cost_usd: float, prices: dict[str, Price], role: Role):
        self.prices, self.role, self.model = prices, role, role.model
        self.items: list[dict] = []
        self.final_text = ""
        self.session_cost_usd = prior_cost_usd
        self.session_id: str | None = None
        self.error: str | None = None
        self.ended = False
        # How the round's last reply ended: "length" (cut off at the reply limit), "context" (no room left),
        # "unclear" (cut off by one of the two), "end", or None when the
        # harness does not say. ``cut_replies`` counts the first and third, those the harness recovered from included.
        self.stop: str | None = None
        self.cut_replies = 0

    def feed(self, event: dict) -> None:
        raise NotImplementedError

    def fail(self, message: str) -> None:
        self.error = message
        self.items.append(error_item(message))


class Adapter(Protocol):
    def write_config(self, home: Path, role: Role, prices: dict[str, Price]) -> str: ...
    def env(self, role: Role, prices: dict[str, Price]) -> dict[str, str]: ...
    def argv(self, s: Session, message: str) -> list[str]: ...
    def parser(self, prior_cost_usd: float, prices: dict[str, Price], role: Role) -> Parser: ...


def as_json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def block_text(content) -> str:
    """Text of a content value that is a string or a list of {type: text, text} blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return "" if content is None else as_json(content)


from fg.harness.adapters import claude_code, codex, pi  # noqa: E402  (they use the helpers above)

ADAPTERS: dict[str, Adapter] = {"claude-code": claude_code.ADAPTER, "pi": pi.ADAPTER, "codex": codex.ADAPTER}
