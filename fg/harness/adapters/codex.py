"""Codex CLI 0.177.4: `codex exec --json`. The kit writes ~/.codex/config.toml: OpenRouter through the key proxy
(which adds the provider pin: Codex cannot send it), web search off, and no Codex sandbox (its bwrap sandbox cannot
run in the container; the container is the sandbox). Model and settings live in the config file because `codex exec resume` takes no --sandbox."""
from __future__ import annotations

import json
from pathlib import Path

from fg.eval.config import Price, Role
from fg.harness.adapters import DUMMY_KEY, Parser, as_json, pinned_url
from fg.harness.types import Session, call_item, message_item, output_item

TOOL_ITEM_SKIP = {"id", "type", "status", "aggregated_output", "exit_code"}


class CodexParser(Parser):
    def feed(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "thread.started" and event.get("thread_id"):
            self.session_id = event["thread_id"]
        elif kind == "item.completed":
            self._item(event.get("item") or {})
        elif kind == "turn.completed":
            self.ended = True
            self.error = None  # earlier `error` events were transient (e.g. reconnects): the turn finished
            # a running session total; never below the prior (a resume after a killed round)
            self.session_cost_usd = max(self.session_cost_usd, self._price(event.get("usage") or {}))
        elif kind == "turn.failed":
            self.ended = True
            self.fail(f"codex turn failed: {(event.get('error') or {}).get('message', '')}".strip())
        elif kind == "error":
            self.fail(f"codex error: {event.get('message', '')}".strip())

    def _item(self, item: dict) -> None:
        kind, item_id = item.get("type"), item.get("id", "")
        if kind == "agent_message":
            if item.get("text"):
                self.items.append(message_item("assistant", item["text"]))
                self.final_text = item["text"]
        elif kind == "reasoning" or not kind:
            return
        elif kind == "error":
            self.fail(f"codex error: {item.get('message', '')}".strip())
        else:  # command_execution, file_change, mcp_tool_call, web_search, todo_list, ...
            args = {k: v for k, v in item.items() if k not in TOOL_ITEM_SKIP}
            self.items.append(call_item(kind, as_json(args), item_id))
            if kind == "command_execution":
                out = item.get("aggregated_output") or ""
                if item.get("exit_code") not in (None, 0):
                    out = f"{out}\n[exit code {item['exit_code']}]".lstrip("\n")
            else:
                out = as_json({k: item[k] for k in ("status", "result", "error") if k in item})
            self.items.append(output_item(item_id, out))

    def _price(self, usage: dict) -> float:
        """Codex's usage is a running session total; cached input at cache_read, cache writes at cache_write,
        the rest of the input at input, output (reasoning included) at output."""
        p = self.prices[self.model]
        total_in = usage.get("input_tokens") or 0
        cached = usage.get("cached_input_tokens") or 0
        written = usage.get("cache_write_input_tokens") or 0
        fresh = max(total_in - cached - written, 0)
        cost = (fresh * p.input + cached * (p.input if p.cache_read is None else p.cache_read)
                + written * (p.input if p.cache_write is None else p.cache_write)
                + (usage.get("output_tokens") or 0) * p.output)
        return cost / 1e6


class Codex:
    def config_toml(self, role: Role) -> str:
        name = "OpenRouter" if role.backend == "openrouter" else role.backend
        lines = [f"model = {json.dumps(role.model)}", f"model_provider = {json.dumps(role.backend)}"]
        if role.reasoning_effort:
            lines.append(f"model_reasoning_effort = {json.dumps(role.reasoning_effort)}")
        lines += ['web_search = "disabled"', 'sandbox_mode = "danger-full-access"', 'approval_policy = "never"',
                  "check_for_update_on_startup = false", "",
                  f"[model_providers.{role.backend}]", f'name = "{name}"',
                  f'base_url = "{pinned_url(role)}"', f'env_key = "{self._key_env(role)}"',
                  'wire_api = "responses"']
        return "\n".join(lines) + "\n"

    def write_config(self, home: Path, role: Role, prices: dict[str, Price]) -> str:
        text = self.config_toml(role)
        path = home / ".codex" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return text

    def env(self, role: Role, prices: dict[str, Price]) -> dict[str, str]:
        return {self._key_env(role): DUMMY_KEY}

    def _key_env(self, role: Role) -> str:
        return "OPENROUTER_API_KEY" if role.backend == "openrouter" else "FG_BACKEND_API_KEY"

    def argv(self, s: Session, message: str) -> list[str]:
        if s.harness_session_id:
            return ["codex", "exec", "resume", "--json", "--skip-git-repo-check", s.harness_session_id, message]
        return ["codex", "exec", "--json", "--skip-git-repo-check", message]

    def parser(self, prior_cost_usd: float, prices: dict[str, Price], model: str) -> Parser:
        return CodexParser(prior_cost_usd, prices, model)


ADAPTER = Codex()
