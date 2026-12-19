"""Claude Code 2.1.347: `claude -p --output-format stream-json`. No config files; env points it at the key proxy."""
from __future__ import annotations

from pathlib import Path

from fg.eval.config import Price, Role
from fg.harness.adapters import DUMMY_KEY, Parser, as_json, backend_url, block_text
from fg.harness.types import Session, call_item, message_item, output_item

# Web access and fan-out to other agents are off for every builder (2.1.347's subagent tool is `Task`).
DISALLOWED_TOOLS = ("WebSearch", "WebFetch", "Task", "SendMessage", "ListAgents", "Workflow")


class ClaudeCodeParser(Parser):
    """Cost: until `result`, prior + this round's assistant usage priced from prices.yaml (last usage seen per
    message id: a message's events repeat its usage); on `result`, the stream's running session total."""

    def __init__(self, prior_cost_usd: float, prices: dict[str, Price], model: str):
        super().__init__(prior_cost_usd, prices, model)
        self.prior_cost_usd = prior_cost_usd
        self._usage: dict[str, dict] = {}

    def feed(self, event: dict) -> None:
        kind = event.get("type")
        if self.session_id is None and event.get("session_id"):
            self.session_id = event["session_id"]
        if kind == "assistant":
            message = event.get("message") or {}
            if message.get("usage"):
                self._usage[message.get("id") or f"anon-{len(self._usage)}"] = message["usage"]
                self.session_cost_usd = self.prior_cost_usd + self._estimate()
            for block in message.get("content") or []:
                if block.get("type") == "text" and block.get("text"):
                    self.items.append(message_item("assistant", block["text"]))
                elif block.get("type") == "tool_use":
                    self.items.append(call_item(block.get("name", ""), as_json(block.get("input") or {}),
                                                block.get("id", "")))
        elif kind == "user":
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result":
                    self.items.append(output_item(block.get("tool_use_id", ""), block_text(block.get("content"))))
        elif kind == "result":
            self.ended = True
            if event.get("total_cost_usd") is not None:
                # a running session total; never below the prior (a resume after a killed round)
                self.session_cost_usd = max(self.prior_cost_usd, float(event["total_cost_usd"]))
            result = event.get("result")
            self.final_text = result if isinstance(result, str) else self._last_text()
            if event.get("is_error"):
                self.fail(f"claude {event.get('subtype') or 'error'}: {result or ''}".strip())

    def _estimate(self) -> float:
        p = self.prices.get(self.model)
        if p is None:
            return 0.0
        total = 0.0
        for u in self._usage.values():
            total += (u.get("input_tokens") or 0) * p.input + (u.get("output_tokens") or 0) * p.output
            total += (u.get("cache_read_input_tokens") or 0) * (p.input if p.cache_read is None else p.cache_read)
            total += (u.get("cache_creation_input_tokens") or 0) * (p.input if p.cache_write is None else p.cache_write)
        return total / 1e6

    def _last_text(self) -> str:
        texts = [i["data"]["content"][0]["text"] for i in self.items if i["type"] == "message"]
        return texts[-1] if texts else ""


class ClaudeCode:
    def write_config(self, home: Path, role: Role, prices: dict[str, Price]) -> str:
        """Nothing to write: the settings are flags and env. Returns them, for the agent hash."""
        return as_json({"flags": self._flags(role), "env": self.env(role)})

    def env(self, role: Role) -> dict[str, str]:
        return {"ANTHROPIC_BASE_URL": backend_url(role).removesuffix("/v1"),
                "ANTHROPIC_AUTH_TOKEN": DUMMY_KEY, "ANTHROPIC_API_KEY": "",
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}

    def _flags(self, role: Role) -> list[str]:
        return ["--output-format", "stream-json", "--verbose", "--model", role.model,
                "--permission-mode", "bypassPermissions", "--disallowedTools", ",".join(DISALLOWED_TOOLS)]

    def argv(self, s: Session, message: str) -> list[str]:
        # The message goes right after -p: --disallowedTools takes a variadic list and would swallow it.
        resume = ["--resume", s.harness_session_id] if s.harness_session_id else []
        return ["claude", "-p", message, *self._flags(s.role), *resume]

    def parser(self, prior_cost_usd: float, prices: dict[str, Price], model: str) -> Parser:
        return ClaudeCodeParser(prior_cost_usd, prices, model)


ADAPTER = ClaudeCode()
