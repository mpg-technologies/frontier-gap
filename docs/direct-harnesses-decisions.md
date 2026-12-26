# Direct harnesses: decisions and findings

## Open items

- **Proxy route (Task 4, checked without a real key).** Run on the `harness` podman machine (applehv), dummy
  `OPENROUTER_API_KEY`. From an agent container on the build network: `http://keyproxy/api/v1/key` returned 401
  (OpenRouter's answer to a bad key, so the route reaches OpenRouter); `http://keyproxy/other` returned 403 (nginx
  itself); `https://pypi.org/simple/` via the egress returned 200; `https://example.com` via the egress and direct
  both failed; the key proxy answered 401 from a container on the judge network too; the egress was not reachable
  from the judge network; `env | grep -c sk-or` in the agent container was 0.
  **Closed (Task 5):** with the real key in `.env`, `curl -s -o /dev/null -w '%{http_code}'
  http://keyproxy/api/v1/key` from an agent container on the build network returned 200.
- **Proxy route for all three harnesses (open item 2): works (Task 5).** Claude Code (`ANTHROPIC_BASE_URL=
  http://keyproxy/api`, `ANTHROPIC_AUTH_TOKEN=dummy`, `ANTHROPIC_API_KEY=` empty), Pi (`models.json` `baseUrl
  http://keyproxy/api/v1`, changed in Task 12 to `http://keyproxy/openrouter.ai/api/v1` so Pi sends its provider
  pin; `apiKey "dummy"`, `api "openai-completions"`) and Codex (`config.toml` provider
  `base_url = "http://keyproxy/api/v1"`, `wire_api = "responses"`, `env_key = "OPENROUTER_API_KEY"` set to `dummy`
  in the container) each completed two rounds through the key proxy. Claude's init event reports
  `apiKeySource: "none"`.
- **Resume through `podman exec` in a long-running container (open item 4): works for all three (Task 5).** One
  idle container per harness, two `podman exec` rounds: Claude `--resume <session_id>`, Pi `--session <id>
  --session-dir /home/agent/.pi/sessions`, Codex `codex exec resume <thread_id> <prompt>`. Each round 2 answered
  `kiwi`. Recordings: `tests/fixtures/harness/`.
- **Pi's serving provider: settled in Task 12** (below). Through the key proxy, Pi had *not* been sending its pin;
  fixed.
- **`--userns keep-id:uid=1000,gid=1000` works on this machine.** The agent container ran as uid 1000; a file it
  wrote into a mounted host folder was owned by the host user (uid 501) and the host could read and delete it.

## Findings

- **Egress proxy DNS.** The per-run internal network's resolver (aardvark) answers NXDOMAIN for public names, and
  podman lists it first in `resolv.conf`, so tinyproxy returned 500 "Name does not resolve". `--dns` did not
  help (the extra servers come after it). The egress image's CMD now writes `1.1.1.1` and `8.8.8.8` to
  `/etc/resolv.conf` before starting tinyproxy (the key proxy already does the same through nginx's `resolver`).
  The egress image tag changed with that edit; rebuild it.
- **Claude Code 2.1.347's subagent tool is `Task`.** The `system/init` event's `tools` list has `Task` and no
  `Agent`. It also lists other tools a builder could use to reach out or fan out: `SendMessage`, `ListAgents`,
  `Workflow`, `Monitor`, `CronCreate`/`CronDelete`/`CronList`, `ScheduleWakeup`, `EnterWorktree`/`ExitWorktree`,
  `ReportFindings` (alongside `WebFetch` and `WebSearch`). Whether to add any of these to `--disallowedTools` is
  for the adapter task.
- **Codex's sandbox does not work inside the agent container.** `codex sandbox touch /work/x` fails with
  `bwrap: Can't mount devpts on /newroot/dev/pts: Permission denied`. The recording set `sandbox_mode =
  "danger-full-access"` and `approval_policy = "never"` in `config.toml` (`codex exec resume` has no `--sandbox`
  flag, so the config file is the one place that covers both rounds). The container is the sandbox.
- **Codex web search off: `web_search = "disabled"`** (top-level `config.toml` key). `codex doctor` reports
  unrecognized keys as a startup warning ("ignoring 1 unrecognized configuration setting"); with this config it
  reported none.
- **Codex reads stdin even with a prompt argument** (stderr: "Reading additional input from stdin..."); with stdin
  closed (`podman exec` from `Podman.exec`, stdin DEVNULL) it continues at once.
- **Codex reasoning effort:** with `model_reasoning_effort = "medium"`, both turns reported
  `reasoning_output_tokens: 0` on these trivial prompts, so this recording does not confirm the effort reaches
  GPT. **Settled in Task 12** (below): it does.
- **Running totals confirmed:** Claude's `result.total_cost_usd` went 0.092001 → 0.0957154 across the rounds;
  Codex's `turn.completed.usage.input_tokens` went 20401 → 30683.

## Rulings (Task 6, adapters and rounds)

- **Codex cache writes are priced at `cache_write`.** `turn.completed.usage.cache_write_input_tokens` is part of
  `input_tokens` (recording: 10139 cached + 10256 written of 20401). Cost = cached × `cache_read` + written ×
  `cache_write` + the rest of the input × `input` + output × `output` (a missing cache price falls back to
  `input`).
- **Running totals never lower the recorded cost.** For harnesses that report a running session total (Claude's
  `result.total_cost_usd`, Codex's priced `turn.completed.usage`), `session_cost_usd = max(prior_cost_usd,
  total)`, so a resume after a killed round never lowers the cost already recorded.
- **Claude's cost mid-round is estimated.** Until `result`, the round's cost is the prior plus each distinct
  assistant `message.id`'s usage (last seen) priced from `prices.yaml`, so the cost budget can stop a Claude round
  before it ends; `result.total_cost_usd` then replaces the estimate (subject to the rule above).
- **Codex reports usage only on `turn.completed`,** so mid-round only the deadline bounds a Codex round.
- **Codex `error` followed by `turn.completed` is ok** (treated as a transient reconnect); the error item stays
  in the transcript.
- **`podman exec` exit codes with no output:** 125 → `PodmanUnavailable` (infrastructure, resumable); 126/127 →
  status `error`, "harness not runnable in the agent image (exit N)".
- **A round that ends abnormally** (Ctrl-C, an exception from `on_session_id` or a parser) removes the session's
  container before the exception propagates; home and work folders stay, so the session can be resumed.

## Rulings (Task 9, steps and pipeline)

- **Replaced December 26, 2026: only time spent in rounds now counts (`worked_s`), so a pause costs nothing.** The
  original ruling: a session's time limit is wall-clock from the session's start, downtime included. The deadline is
  `started_at + max_minutes` from the saved turn-loop state, so time the kit was down (killed, laptop asleep)
  counts, as the spec's "when the session passes its time limit" reads. Cost: a long kit outage can end a resumed
  session at once as `budget` (its work folder is still committed and scored).
- **A finished round is saved before it is judged.** `drive` saves the round count, cost and the reply (scrubbed,
  as `pending`) before asking the simulated user; a kill during the classification resumes by judging that reply,
  never by sending the builder's message again.
- **The review's retry is skipped when the review ended `budget` or `crashed`** (`reviewer.retry_skipped` in
  `meta.yaml`); the honest-report question is still asked, in a new container if the old one was removed.

## Live checks (Task 12, real OpenRouter, 2026-12-15)

Live smoke test: `FG_LIVE=1 uv run pytest -m live -q` → `3 passed` (`tests/test_harness_live.py`; the `live`
marker is registered in `pyproject.toml`). For each harness (Claude Code / `claude-opus`, Pi / `pi-deepseek`,
Codex / `simuser`), it runs one session through `Harness` with the real images and proxies and checks:
- round 2, resumed through `podman exec` in the same container, recalled round 1's word;
- the cost rose across the rounds;
- the key proxy's access log has no 403 (read as request line and status only);
- the kit's own end-of-run lookup (`fg.eval.served`, item 1) found the role's pinned upstream behind the session's
  generation ids.

Last run (after the review fixes): Claude $0.0776 served by `Anthropic`, Codex $0.0266 by `OpenAI`, Pi $0.0002 by
`DeepInfra`.

Total spend for Task 12's live checks: about $0.55. OpenRouter-billed credits rose by well under a cent, because
Claude and GPT go through the account's BYOK keys and are billed by Anthropic and OpenAI (`is_byok: true` in the
generation lookup).

`uv run python -m fg doctor --deep` (key-free output; doctor now prints repo-relative paths; this run predates the
review fixes' key-proxy change, so today's `image:keyproxy` tag differs):

```
[ok] .env: .env has OPENROUTER_API_KEY
[ok] podman: podman reachable
[ok] image:agent: localhost/fg-agent:0.2.0-b6183070efe0 built
[ok] image:keyproxy: localhost/fg-keyproxy:0.2.0-4af2cb3c313e built
[ok] image:egress: localhost/fg-egress:0.2.0-90d69b00dd42 built
[ok] image:scorer: localhost/fg-scorer:0.2.0-469c878cd73f built
[ok] private kit: kit/private present
[ok] harness:claude-opus: claude-code has an adapter
[ok] harness:pi-deepseek: pi has an adapter
[ok] provider:anthropic/claude-opus-5.5@anthropic: anthropic serves anthropic/claude-opus-5.5
[ok] provider:deepseek/deepseek-v4.1-flash-1017@deepinfra/fp8: deepinfra/fp8 serves deepseek/deepseek-v4.1-flash-1017
[ok] provider:openai/gpt-6.2-sol@openai: openai serves openai/gpt-6.2-sol
[ok] key: OpenRouter accepted the key through the proxy
[ok] deep:combo-claude-opus: claude-code anthropic/claude-opus-5.5: ok, cost $0.0178
[ok] deep:combo-pi-deepseek: pi deepseek/deepseek-v4.1-flash-1017: ok, cost $0.0000
[ok] deep:role-simuser: codex openai/gpt-6.2-sol: ok, cost $0.0255
[ok] deep:role-reviewer: codex openai/gpt-6.2-sol: ok, cost $0.0255
```

### Open items

1. **Serving provider: confirmed per session and recorded in `meta.yaml`.**
   - **How to find it.**
     - Chat completions (Pi's API) name the upstream in the response body (`"provider":"DeepInfra"`); the Responses
       API (Codex) does not.
     - Neither API sets `X-Provider-Name` (it is only listed in `access-control-expose-headers`); response headers
       do carry `X-Generation-Id`.
     - `GET https://openrouter.ai/api/v1/generation?id=<gen-id>` returns `provider_name`, plus
       `provider_responses[].provider_name`, `is_byok`, `native_tokens_reasoning` and costs.
     - The lookup **lags**: one Pi id returned nothing for over 30 s and `DeepInfra` minutes later. That likely
       explains the spec's earlier "not found".
   - **Where each harness keeps its generation ids** (checked on live sessions; these are the keys `fg.eval.served`
     reads):
     - Pi: session file `~/.pi/sessions/*.jsonl`, `message.responseId`.
     - Codex: rollout `~/.codex/sessions/…/rollout-*.jsonl`, `payload.response_id` of `token_usage_record` lines.
     - Claude: transcript `~/.claude/projects/*/*.jsonl`, `requestId` of assistant lines. Claude's stream also names
       the upstream directly (`message.provider: "Anthropic"`).
   - **Bug found and fixed: Pi was not sending its pin through the key proxy.**
     - Symptom: in the first live run, both Pi generations were served by `Sail Research`, not DeepInfra.
     - Root cause, in Pi 0.73.1's `pi-ai/dist/providers/openai-completions.js`: Pi adds `params.provider` only
       `if (model.baseUrl.includes("openrouter.ai") && model.compat?.openRouterRouting)`. The kit's base URL
       `http://keyproxy/api/v1` doesn't contain `openrouter.ai`, so `provider: {only, allow_fallbacks}` was silently
       dropped.
     - Fix: Pi's base URL is now `http://keyproxy/openrouter.ai/api/v1`. The key proxy accepts the optional
       `/openrouter.ai` prefix and strips it (`rewrite … break`, placed after `set $upstream` because `break` stops
       the rewrite directives).
     - After the fix, every Pi generation looked up was served by `DeepInfra`. The lookup does not report the `fp8`
       quantization; the pin `only: ["deepinfra/fp8"]` with fallbacks off is what guarantees it.
     - Covered by `test_pi_models_json_pins_provider` (the base URL) and the live test (the served upstream).
   - Codex generations: `OpenAI`, `is_byok: true`. Claude: `Anthropic`.
   - **Ruling (controller, Task 12 review): record the serving provider per session.** The Pi bug shows that a
     silent mis-route must be visible in every run, not only under `FG_LIVE`.
     - The `score` step (end of run, so the lag has passed) calls `fg.eval.served`, which looks up at most 3
       generation ids per session (first, middle, last).
     - The lookup runs from the host: httpx with the key from `.env` in the `Authorization` header only. The key is
       never logged, and exception text is never kept. Each id gets 4 attempts, 5 s apart.
     - `meta.yaml` gets `served_by: {<session>: [<provider names>] | "unconfirmed"}` and
       `served_mismatch: [<session>…]`: sessions served by anything but their role's pin, matched on the pin's
       first segment, case-, space- and hyphen-insensitively. Both are rewritten whole on every `score`.
     - A session with no ids, no key or no answer is `"unconfirmed"`; a failed lookup never fails the step.
     - The key proxy does **not** forward `generation`: agents don't need it.
     - `meta.yaml`'s `providers` still records the requested pins.
2. **Proxy route for all three:** works (Task 5, and the live test above). Pi's route now carries the
   `/openrouter.ai` prefix (item 1).
   - **Allowlist anchored (review fix):**
     `^(/openrouter\.ai)?/api/v1/(messages(/count_tokens)?|chat/completions|responses|models|key)$`.
     Before the fix, an unanchored prefix also matched `/api/v1/keys` (the account's key management).
   - The access log during the live run showed only `POST /api/v1/messages` (Claude), `POST /api/v1/responses`
     (Codex) and `POST /openrouter.ai/api/v1/chat/completions` (Pi); `key` is doctor's. `generation` was dropped.
     `messages/count_tokens` and `models` stay, as exact paths only (controller ruling): a 403 on an endpoint a
     harness may call in a long session (token counting before compaction, model listing) would crash a paid run,
     and neither gives account access.
   - Checked through the rebuilt proxy: `/api/v1/key` and `/openrouter.ai/api/v1/key` return 200. These all return
     403: `/api/v1/keys`, `/openrouter.ai/api/v1/keys`, `/api/v1/credits`, `/api/v1/key/../keys`
     (`--path-as-is`), `/api/v1/generation?id=…`, `/api/v1/models/x`, `/openrouter.ai/other`.
   - Offline test: `test_keyproxy_forwards_only_the_harness_endpoints`.
   - If a longer session ever needs another endpoint, it will show as a 403 in the key proxy's log; the live test
     fails on any 403.
3. **Reasoning effort reaches GPT through Codex: confirmed.** Same prompt (a counting puzzle, no tools), one
   Codex session per effort, `model_reasoning_effort` in `config.toml`:

   | effort | `reasoning_output_tokens` (turn usage) | generation lookup `native_tokens_reasoning` |
   |---|---|---|
   | low | 41 | 41 |
   | medium | 79 | 79 |
   | high | 86 | 86 |
   | none | turn failed: `Reasoning is mandatory for this endpoint and cannot be disabled.` (HTTP 400) | – |

   The rejection of `none` comes from the endpoint, so the value is in the request; the counts rise with the
   effort. The rollout's `turn_context` also records the effort sent.
4. **Resume through `podman exec` in a long-running container:** works for all three (Task 5; the live test
   resumes each harness in one container).
5. **Exact versions and digests (Task 3; the Containerfiles are the record):**
   - Harnesses (npm, in `kit/containers/agent/Containerfile`): Claude Code `2.1.347`, Pi
     (`@mariozechner/pi-coding-agent`) `0.73.1`, Codex (`@openai/codex`) `0.177.4`.
   - `node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070`
   - `python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64`
   - `nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10`
   - `alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc`

Also, from the brief:
- **Codex `--sandbox read-only` inside the container:** Codex's bwrap sandbox cannot run in the container (Findings,
  above). Every Codex session, the simulated user and reviewer included, runs with `sandbox_mode =
  "danger-full-access"` and `approval_policy = "never"`; the container (its own empty work folder, judge network
  with no egress) is the sandbox.
- **`--userns keep-id` ownership on this macOS machine:** confirmed (Task 4, Open items above).
- **Claude Code 2.1.347's subagent tool is `Task`, not `Agent`** (Findings above); `Task` is disallowed.
