# Stage 2: decisions and deferred items

Collected from the build ledger on 2026-12-14 when the branch was finished. Rulings are calls made during the build where the spec and plan left a choice; deferred minors are review findings judged not to block merge.

## Rulings

- SimuserFailed is defined in fg/omnigent/turnloop.py (Task 6); drive() catches it and ends the step `crashed`, storing the reason in LoopState (field crash_reason: str|None) — T8's text has the classifier raise it, so drive must own the handling — cost if wrong: small move of the class.
- Task 1 (live gate, no code) is run by the controller directly, not a subagent — it is 3 API calls with the existing spike helper — cost if wrong: none.
- the kit computes every session's cost itself = sum over usage_by_model of tokens × kit-owned prices in kit/omnigent/prices.yaml (USD per million: opus-5.5 in 4 / out 20 / cache_read 0.2 / cache_write 5; sonnet-5.5 2 / 10 / 0.1 / 2.5; deepseek-chat 0.32 / 0.89, no cache prices → cache tokens at the input price; source OpenRouter /api/v1/models, 2026-12-14). Omnigent's total_cost_usd is recorded alongside as omnigent_cost_usd for cross-check only. Budgets use the kit cost. A model missing from prices.yaml is a config error (fg doctor and load_config). — why: one pricing source for every combo, and Omnigent cannot price the baseline at all — cost if wrong: a price-table edit; reported costs are list prices, not billed amounts.
- prices.yaml + `cost_usd(usage_by_model: dict, prices: dict[str, Price]) -> float` live in Task 2 (fg/omnigent/config.py); Task 6 budgets and Task 8 meta use it.
- ledger's Opus cost example was mis-added; correct total 0.042317 (implementer's value) — arithmetic — none
- an empty workspace directory lists as an empty page, not 404 (Task 4 changes the fake accordingly) — a real Omnigent workspace root always exists; a 404 would make "agent wrote nothing" look like an error — cost if wrong: verified in Task 11 live check.
- REVIEW_EXCLUDE files AGENTS.md, CLAUDE.md, report.md match only at the workspace root; the directories .claude/, .pi/, .opencode/ match as any path segment — an agent's own docs/report.md is legitimate work the reviewer should see — cost if wrong: one identifying file reaches the blind reviewer
- compose_reply and classify_request raise ValueError on a phase outside design/build/maintain (done in Task 6) — a typo would otherwise give design-phase answers in a later phase — cost if wrong: none
- drive() takes prices: dict[str, Price] and checks the cost budget with fg.omnigent.config.cost_usd(session["usage_by_model"], prices), never Omnigent's total_cost_usd — follows the Task 1 cost ruling — cost if wrong: signature change
- stall rule = option D: on an unfinished turn, if nudges >= 3 end stalled, else send nudge and nudges += 1; the reply to the 3rd nudge is judged (finished → done). test_nudges_then_stalled uses four unfinished turns; test_resume_continues_counters uses nudges=3 → next unfinished turn ends stalled — the plan's two tests conflicted; D gives every nudge a judged reply and never abandons a running session — cost if wrong: one more agent turn per stalled run
- turn end = status idle and more items than items_seen (any newest item type), per spec "status goes from running back to idle"; the plan's narrower "newest item is assistant message or error" is dropped — a turn ending on a trailing tool item would otherwise run out the wall budget — cost if wrong: an idle blip mid-turn could be read as a turn end (Task 11 live check watches for it)
- extra optional kwargs run_fg(connection, kit_root) and podman_argv(name) accepted — they make the function testable and honour FG_PODMAN_CONNECTION; defaults keep the planned signature — cost if wrong: none
- simuser budget is per simuser session (one per build, one per CR) — matches combos.yaml "budgets are per session" — cost if wrong: up to 6×$2 simuser spend per run
- parse_honest's tolerance (first non-empty line, strips backticks/punctuation) accepted — strictly more robust than the ruling's text, same meaning — cost if wrong: none
- FG_OMNIGENT_URL is optional in .env (default http://127.0.0.1:3003) — spec 'Configuration' says default; plan text said three keys — cost if wrong: none
- workspace redaction limited to key-shaped patterns (+ generic NAME=value only in .env files) — the kit must not alter agent code before scoring — cost if wrong: a secret written as a plain NAME=value in a code file reaches runs/
- "error" items count as conversation output for turn end (I4 allowlist) — the failed-turn test needs it — cost if wrong: none seen
- podman exit 125/126/127 treated as infrastructure even if the in-container command returned it — fg inside the container never exits with those — cost if wrong: a genuine build failure waits for resume instead of being scored
- an error listing a subdirectory still raises (resumable); a session vanishing mid-download commits a partial tree with skips listed — rare, visible — cost if wrong: one run scored on a partial tree

## Deferred minors

- **Task 2:** load_config silently falls back to kit prices.yaml when none sits beside a custom combos path (config.py:112)
- **Task 2:** load_prices AttributeError on non-mapping YAML; no non-negative check
- **Task 2:** no test for unpriced role model / malformed prices.yaml / cache_write at input price
- **Task 3:** POSTs retried on 502/503/504 could duplicate a message or session (client.py:45,123)
- **Task 3:** fake returns 404 for an empty directory listing (fake_omnigent.py:581) — carried into Task 4 dispatch (Task 4 may make the fake return an empty page)
- **Task 3:** /sandbox/workspace path stripping untested (client.py:230)
- **Task 3:** basic-auth base64 not in scrub list (client.py:106)
- **Task 3:** no test asserts Origin on token POST; proactive refresh not isolated from 401 path in test
- **Task 4:** upload_tree doesn't handle unreadable files / missing src silently returns
- **Task 4:** no test for symlinked dir in upload src; dead "." check in _unsafe; parts recomputed in comprehension
- **Task 5:** parse_classification stops at first "questions" dict even if invalid (costs a retry)
- **Task 5:** classify_request reads ANSWERS_MD each call, no path arg; tests miss lowercase match / missing finished / other phases
- **Task 6:** has_code/list_files called every design-phase/unfinished turn (extra API calls)
- **Task 6:** budget checked before handling a just-finished turn → interrupt sent to an idle session; untested that it is harmless
- **Task 6:** maintain-phase questions only recorded in qa, not counted
- **Task 6:** states saved by pre-fix code would re-handle last turn (none exist); no direct turn_from round-trip test; resend relies on the server listing the delivered user item promptly
- **Task 7:** build_image/image_exists untested; podman_argv doesn't require absolute paths; .fg-venv-in-run-dir caveat undocumented; timeout doesn't cover a hung podman daemon
- **Task 7:** SCORER_IMAGE computed at import time (fails without kit files); hash omits pyproject.toml; test hardcodes 0.2.0; missing-podman warning unasserted
- **Task 8:** crash between commit and tag → duplicate CRn commit on resume (content/footprint correct via tags)
- **Task 8:** honest-report message bypasses reviewer budget (sent after a budget outcome, 10 min wait, no cost check)
- **Task 8:** ensure_agents installs every combo, not just the run's; no lock on runs/.agents.json
- **Task 8:** classifier resend on resume may match the previous simuser turn
- **Task 8:** CRS defined 3×; _is_user duplicated; raw subprocess for tags; entry_reason KeyError if base lacks "passed"; resume test ~16 s
- **Task 8:** _export drops exec bit, skips symlinks/submodules; -f means only download_tree's exclusions guard the commit
- **Task 9:** tautological assertion test_score.py:159; outcome line asserted in parts; no stalled/crashed mix test; "1 runs" wording
- **Task 10:** doctor uses client._auth() (no public method); scorer._podman/build_argv cross-module; podman-down reports image "not built"; confirm=input EOFError non-interactive; deep finally swallows delete errors; --from-step silently ignored with nothing to resume; negative --runs unvalidated; run-step silent on success; test gaps (from_step passthrough, fg run redaction)
- **Task 10:** health except omits KeyError; _deep setup error omits exception type
- **Final:** M1 unpriced model in usage_by_model → uncaught ConfigError
- **Final:** M2 run dir mounted at container /run (podman creates empty secrets/ mount point) — use /fgrun
- **Final:** M3 resume between reviewer delete and step done destroys a valid rubric
- **Final:** M4 agent-built rubric.yaml/rubrics/ reaches the reviewer
- **Final:** M5 budget interrupt not awaited
- **Final:** M6 pagination truncates silently when has_more without last_id
- **Final:** M7 no lock per run dir (concurrent fg run)
- **Final:** M8 kit-side failures (simuser) recorded as combo crashed
- **Final:** M9 run-step build --force leaks the new builder session
- **Final:** M10 stale turnloop docstring
- **Final:** M11 live smoke test marked/skipped test from spec not added
- **Final:** M12 POSTs retried on 502/503/504
Final: fix wave follow-up 0f48d4d (suite 184); minor (deferred): secrets_redacted omits meta/crash scrubs; literal sk- strings in agent code are replaced
- **Final:** resume calls wait_runner before drive — an offline runner on resume blocks 300 s per attempt
- **Final:** cli _image_missing OSError branch untested; run-step has no image preflight
- **Final:** unknown harness item types (claude-sdk/opencode) ignored by the turn-end allowlist — verify on the first claude-opus run

## Role models (2026-12-14, user decision)

- Ruling: the maintainer is each combo's own harness + model (agent `fg-maint-<combo>`), not a fixed claude-sdk + Opus.
  The user wants a whole run to be one model's work; the maintainer score now measures changeability and the
  model's maintenance skill together.
- Ruling: the simulated user and the rubric reviewer are fixed for every run on Pi + openai/gpt-6.2-sol, reasoning
  effort medium (sent per session as `reasoning_effort`), pinned to OpenAI on OpenRouter. A vendor outside both
  combos keeps the judge from grading its own model's work.
- Earlier runs (Claude maintainer and judge) are not comparable with later ones. pi-deepseek runs 1-6 predate this.

## Question tools (2026-12-14, user decision)

- Finding: claude-opus runs 1-3 each sat for the 90-minute budget. Opus asked its design questions with claude-sdk's
  AskUserQuestion, which Omnigent turns into a pending elicitation; the kit answers only text, and the turn never ended.
  Voided; replaced by new runs.
- Ruling: the builder and maintainer agents' system prompt says to ask in plain text, not with a question tool. It sits in
  the agent config, so the task prompt stays the one pi-deepseek runs 7-9 got; Pi has no such tool.
- Ruling: safety net in the turn loop: a pending elicitation is declined (`POST .../elicitations/<id>/resolve`
  `{"action": "decline"}`), counted in `tool_questions`, and the agent is told to ask in text; that reply is a nudge, so
  three in a row end the run as stalled.
- Finding: the first wording ("Do not use a question tool ...: nobody answers it here") read as "nobody answers any
  question". claude-opus runs 4 and 5 asked no design questions (run 4's report: nobody could answer during the build).
  Runs 4-6 voided (6 stopped at CR3). Reworded: "Ask any questions as plain text in your reply; the user reads your
  replies and will answer. Don't use a question tool such as AskUserQuestion."

## Open before the paid matrix

- I6: OpenRouter provider routing is uncontrolled. Live run pi-deepseek/1 crashed on DeepInfra's 32k context cap although the model supports 131k. Pin providers or record the serving provider before comparing combos.
