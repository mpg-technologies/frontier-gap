"""Claude Code 2.1.347: `claude -p --output-format stream-json`. No config files; env points it at the key proxy.
Models outside Anthropic get three extras: the provider pin (added by the key proxy), every background call on the
same model, and a cost priced from tokens, since Claude Code prices only Anthropic's models."""
from __future__ import annotations

from pathlib import Path

from fg.eval.config import Price, Role, reply_limit
from fg.harness.adapters import DUMMY_KEY, Parser, as_json, backend_url, block_text, pinned_url
from fg.harness.types import Session, call_item, message_item, output_item

# Web access and fan-out to other agents are off for every builder (2.1.347's subagent tool is `Task`).
DISALLOWED_TOOLS = ("WebSearch", "WebFetch", "Task", "SendMessage", "ListAgents", "Workflow")


# What Claude Code tells the model after a cut-off, before it goes on by itself (at most three times in a row).
RECOVERY = "Output token limit hit."

# It says the same for a full context. Which of the two it was shows only in the message it prints when it gives up.
CUTS = {"output_limit": "length", "context_window": "context"}


def is_anthropic(model: str) -> bool:
    return model.startswith("anthropic/")


class ClaudeCodeParser(Parser):
    """Cost: until `result`, prior + this round's assistant usage priced from prices.yaml (last usage seen per
    message id: a message's events repeat its usage); on `result`, the running session total: the stream's own
    dollars for Anthropic models, its token totals (modelUsage) priced from prices.yaml for others (its dollars if it
    gives no tokens: never free, so the budget still holds)."""

    def __init__(self, prior_cost_usd: float, prices: dict[str, Price], role: Role):
        super().__init__(prior_cost_usd, prices, role)
        self.prior_cost_usd = prior_cost_usd
        self._usage: dict[str, dict] = {}

    def feed(self, event: dict) -> None:
        kind = event.get("type")
        if self.session_id is None and event.get("session_id"):
            self.session_id = event["session_id"]
        cut = (event.get("api_error_params") or {}).get("cut") if event.get("api_error") == "max_output_tokens" else None
        if kind == "assistant" and cut in CUTS:  # its own words, not the model's
            self.stop = CUTS[cut]
            self.cut_replies = self.cut_replies + 1 if self.stop == "length" else 0
        elif kind == "assistant":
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
            if event.get("isSynthetic") and block_text(content).startswith(RECOVERY):
                self.cut_replies += 1
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result":
                    self.items.append(output_item(block.get("tool_use_id", ""), block_text(block.get("content"))))
        elif kind == "result":
            self.ended = True
            if not is_anthropic(self.model) and event.get("modelUsage"):
                self.session_cost_usd = max(self.session_cost_usd, self._price_session(event["modelUsage"]))
            elif event.get("total_cost_usd") is not None:
                # a running session total; never below the prior (a resume after a killed round)
                self.session_cost_usd = max(self.prior_cost_usd, float(event["total_cost_usd"]))
            result = event.get("result")
            gave_up = self.stop is not None and event.get("api_error") == "max_output_tokens"  # nothing crashed
            self.final_text = result if isinstance(result, str) and not gave_up else self._last_text()
            if event.get("is_error") and not gave_up:
                self.stop = None
                self.fail(f"claude {event.get('subtype') or 'error'}: {result or ''}".strip())
            elif event.get("stop_reason") == "end_turn":
                self.stop = "end"

    def _price_session(self, by_model: dict[str, dict]) -> float:
        p = self.prices[self.model]
        return sum((u.get("inputTokens") or 0) * p.input + (u.get("outputTokens") or 0) * p.output
                   + (u.get("cacheReadInputTokens") or 0) * (p.input if p.cache_read is None else p.cache_read)
                   + (u.get("cacheCreationInputTokens") or 0) * (p.input if p.cache_write is None else p.cache_write)
                   for u in by_model.values()) / 1e6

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
        return as_json({"flags": self._flags(role), "env": self.env(role, prices)})

    def env(self, role: Role, prices: dict[str, Price]) -> dict[str, str]:
        base, extra = backend_url(role).removesuffix("/v1"), {}
        if not is_anthropic(role.model):
            base = pinned_url(role).removesuffix("/v1")
            extra = {f"ANTHROPIC_DEFAULT_{tier}_MODEL": role.model for tier in ("HAIKU", "SONNET", "OPUS")}
        limit = reply_limit(role, prices)
        if limit:
            extra["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(limit)
        return {"ANTHROPIC_BASE_URL": base, **extra,
                "ANTHROPIC_AUTH_TOKEN": DUMMY_KEY, "ANTHROPIC_API_KEY": "",
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}

    def _flags(self, role: Role) -> list[str]:
        effort = ["--effort", role.reasoning_effort] if role.reasoning_effort else []
        return ["--output-format", "stream-json", "--verbose", "--model", role.model, *effort,
                "--permission-mode", "bypassPermissions", "--disallowedTools", ",".join(DISALLOWED_TOOLS)]

    def argv(self, s: Session, message: str) -> list[str]:
        # The message goes right after -p: --disallowedTools takes a variadic list and would swallow it.
        resume = ["--resume", s.harness_session_id] if s.harness_session_id else []
        return ["claude", "-p", message, *self._flags(s.role), *resume]

    def parser(self, prior_cost_usd: float, prices: dict[str, Price], role: Role) -> Parser:
        return ClaudeCodeParser(prior_cost_usd, prices, role)


ADAPTER = ClaudeCode()
