"""Pi 1.12.0: `pi -p --mode json` with a backend selected in ~/.pi/agent/models.json."""
from __future__ import annotations

import json
from pathlib import Path

from fg.eval.config import Price, Role, reply_limit
from fg.harness.adapters import DUMMY_KEY, KEYPROXY, Parser, as_json, backend_url, block_text
from fg.harness.types import Session, call_item, message_item, output_item

SESSION_DIR = "/home/agent/.pi/sessions"
# Pi recognises OpenRouter by "openrouter.ai" in the base URL (older versions dropped the provider pin without it), so
# it reaches the key proxy under this path prefix; the proxy strips it.
BASE_URL = KEYPROXY.replace("/api", "/openrouter.ai/api") + "/v1"
MARGIN_TOKENS, MARGIN_SHARE = 4096, 0.15  # Pi's own, in pi-ai's api/simple-options.js


class PiParser(Parser):
    def feed(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "session" and event.get("id"):
            self.session_id = event["id"]
        elif kind == "message_end":
            msg = event.get("message") or {}
            if msg.get("role") == "assistant":
                self._assistant(msg)
            elif msg.get("role") == "toolResult":
                self.items.append(output_item(msg.get("toolCallId", ""), block_text(msg.get("content"))))
        elif kind == "compaction_end":  # a summary that shortened the conversation is a request of its own
            self.session_cost_usd += _cost((event.get("result") or {}).get("usage"))
        elif kind == "agent_settled":  # after an `agent_end` Pi may still repeat a failed request
            self.ended = True

    def _assistant(self, msg: dict) -> None:
        self.session_cost_usd += _cost(msg.get("usage"))  # per message: Pi's own sum starts again on resume
        for block in msg.get("content") or []:
            if block.get("type") == "text" and block.get("text"):
                self.items.append(message_item("assistant", block["text"]))
                self.final_text = block["text"]
            elif block.get("type") == "toolCall":
                self.items.append(call_item(block.get("name", ""), as_json(block.get("arguments") or {}),
                                            block.get("id", "")))
        if msg.get("stopReason") in ("error", "aborted"):
            self.fail(f"pi {msg['stopReason']}: {msg.get('errorMessage') or ''}".strip())
        else:
            self.error = None  # Pi got past an earlier failed request by itself
        self.stop = self._stop(msg)
        self.cut_replies += self.stop in ("length", "unclear")

    def _stop(self, msg: dict) -> str | None:
        if msg.get("stopReason") in ("stop", "toolUse"):
            return "end"
        usage = msg.get("usage") or {}
        if msg.get("stopReason") != "length":
            return None
        window, output = self.prices[self.model].context_window, usage.get("output") or 0
        used = sum(usage.get(k) or 0 for k in ("input", "cacheRead", "cacheWrite"))
        if used + output >= window:
            return "context"
        # Pi leaves a margin for the input, and without room for the whole limit it asks for less. By how much is not in
        # this message.
        room = window - used - max(MARGIN_TOKENS, MARGIN_SHARE * used)
        return "length" if output and reply_limit(self.role, self.prices) <= room else "unclear"


def _cost(usage: dict | None) -> float:
    """What OpenRouter says it billed, or tokens times the prices in models.json when it does not say."""
    return float(((usage or {}).get("cost") or {}).get("total") or 0.0)


class Pi:
    def models_json(self, role: Role, prices: dict[str, Price]) -> dict:
        p = prices[role.model]
        model = {"id": role.model, "name": role.model, "reasoning": True,
                 "contextWindow": p.context_window, "maxTokens": reply_limit(role, prices),
                 "cost": {"input": p.input, "output": p.output,
                          "cacheRead": p.input if p.cache_read is None else p.cache_read,
                          "cacheWrite": p.input if p.cache_write is None else p.cache_write}}
        if role.backend == "openrouter" and role.provider:
            model["compat"] = {"openRouterRouting": {"only": [role.provider], "allow_fallbacks": False}}
        return {"providers": {role.backend: {"baseUrl": backend_url(role, openrouter=BASE_URL), "apiKey": DUMMY_KEY,
                                             "api": "openai-completions", "models": [model]}}}

    def write_config(self, home: Path, role: Role, prices: dict[str, Price]) -> str:
        text = json.dumps(self.models_json(role, prices), indent=2) + "\n"
        path = home / ".pi" / "agent" / "models.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return text

    def env(self, role: Role, prices: dict[str, Price]) -> dict[str, str]:
        return {"PI_OFFLINE": "1"}

    def argv(self, s: Session, message: str) -> list[str]:
        resume = ["--session", s.harness_session_id] if s.harness_session_id else []
        effort = s.role.reasoning_effort
        thinking = ["--thinking", "off" if effort == "none" else effort] if effort else []
        return ["pi", "-p", "--mode", "json", "--provider", s.role.backend, "--model", s.role.model, *thinking,
                "--session-dir", SESSION_DIR, *resume, message]

    def parser(self, prior_cost_usd: float, prices: dict[str, Price], role: Role) -> Parser:
        return PiParser(prior_cost_usd, prices, role)


ADAPTER = Pi()
