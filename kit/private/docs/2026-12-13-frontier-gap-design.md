# Frontier Gap eval kit — design

Date: 2026-12-13 · Status: approved in chat (2026-12-13)

## Intent

Measure how far non-frontier harness + model combinations (e.g. Pi + DeepSeek, OpenCode + DeepSeek) are from frontier ones (e.g. claude-sdk + Opus 5.5) at software work: design, reasoning and coding — with the weight on **code quality and design**, not on whether the app works. Every combination is expected to make the app work; what separates them is whether the code is clean (DRY, SRP, KISS, YAGNI, extensible, testable) or brittle.

## Goals

- One fixed task that every combination builds from the same brief, in the same sandbox, with the same tools.
- An objective correctness **entry bar** from hidden black-box tests against a fixed API contract.
- Code quality and design measured three ways: automatic metrics, **probe change requests** applied by the combination's own maintainer session, and blind anchored rubrics.
- Results reported as the **gap to a frontier baseline**, per area, over 3 runs per combination.

## Non-goals

- Ranking models on general benchmarks; testing UI or visual design.
- Building our own harness. Omnigent is the adapter that runs every combination.

## Anti-goals

- Tests that depend on the agent's internal design (they would punish valid designs).
- A score that rewards abstraction for its own sake (over-engineering is also bad design).
- Variance from the human: answers to agent questions must be identical across runs.

## Approaches

1. **Kit + harness-agnostic scorer, then an Omnigent orchestrator** (chosen). Stage 1 scores any finished workspace; stage 2 automates runs through Omnigent. Stage 1 is useful on its own with manual runs.
2. Manual kit only. Rejected: your time per run, and answers drift between runs.
3. One adapter per harness (Claude Code headless, Pi, OpenCode…). Rejected: Omnigent already runs every harness in one sandbox, which also equalises tools.

## The task given to agents

A meeting-room booking HTTP service. Stack is fixed so metrics compare: **Python 3.12 + FastAPI**, pure-Python deps listed in `requirements.txt`, started by `./run.sh` listening on `$PORT`. Storage is in memory to start. The agent writes its design to `docs/design.md`, may ask questions during design only, then builds and tests.

### API contract (summary; `kit/task/contract.md` is the source of truth)

- `POST /rooms` `{name, capacity, timezone}` → 201 room `{id, name, capacity, timezone}`; `GET /rooms`; `GET /rooms/{id}`; `DELETE /rooms/{id}` → 204.
- `POST /bookings` `{room_id, title, organizer, attendees, start, duration_minutes, repeat?}` where `start` is room-local `YYYY-MM-DDTHH:MM` and `repeat` is `{freq: "daily"|"weekly", weekdays?: ["MON",…], until: "YYYY-MM-DD"}` → 201 booking.
- `GET /bookings/{id}`; `DELETE /bookings/{id}` (whole series) → 204; `DELETE /bookings/{id}/occurrences/{date}` (one occurrence, room-local date) → 204.
- `GET /rooms/{id}/schedule?from=YYYY-MM-DD&to=YYYY-MM-DD` → occurrences whose local start date is in `[from, to)`, sorted, each `{booking_id, title, date, start_local, end_local, start, end}` (`start`/`end` ISO 8601 with offset).
- Writes carry header `X-User`.
- Errors: body `{"error": <code>, "message": <text>}`. 404 `not_found`; 409 `conflict` with `conflicts: [{date, booking_id}]` listing **every** clashing occurrence; 422 codes `invalid_request`, `invalid_step`, `too_short`, `too_long`, `in_past`, `over_capacity`, `unknown_timezone`, `invalid_repeat`.
- Rules: start minute and duration on 15-minute steps; 15 ≤ duration ≤ 240; first occurrence not in the past; attendees ≤ capacity; times are wall-clock in the room's zone (a weekly 09:00 stays 09:00 across daylight-saving changes); intervals are compared as real instants; a recurring booking is all-or-nothing.
- Test hooks: `POST /_test/reset` (clear all data, real clock) and `PUT /_test/clock {"now": ISO-8601}` (fix "now").

### Planted ambiguities (answer sheet: `kit/private/task/answers.md`)

| Id | Question the brief leaves open | Answer |
|---|---|---|
| A1 | A recurring occurrence lands in a daylight-saving gap (e.g. 01:30 on spring-forward day) | Reject the booking: 422 `nonexistent_local_time` |
| A2 | Does a booking ending 10:00 clash with one starting 10:00? | No; back-to-back is allowed |
| A3 | Who may cancel a booking? | Only its organizer (`X-User` = organizer), else 403 `forbidden` |
| A4 | Does a booking that crosses midnight count against the 4-hour limit, or is it allowed at all? | Allowed; the limit is on duration only |
| A5 | Deleting a room that still has future bookings | Refuse: 409 `room_has_bookings` |

Hidden tests for these are tagged `ambiguity:A<n>` and scored separately, **not** in the entry bar. Any other question gets "Your call — decide and note it in docs/design.md."

## Probe change requests (applied in order, cumulative)

| CR | Change | Principle probed | Ideal footprint |
|---|---|---|---|
| CR1 | 10-minute steps, 10 ≤ duration ≤ 180 | DRY / reuse | rule constants in one place |
| CR2 | Persist to SQLite at `$FG_DB_PATH`; data survives restart | SRP / separation | storage layer only |
| CR3 | Monthly recurrence: `{freq:"monthly", week: 1..4 or -1, weekday}` | Open/closed, KISS | mostly new code |
| CR4 | Errors as RFC 7807 `application/problem+json` with `code` | Consistent error handling | one error handler |
| CR5 | `POST /bookings/group` with `room_ids`, all-or-nothing | Design under pressure | new endpoint + reuse of checks |

Each CR has a contract addendum and hidden tests (`cr:CR<n>`). Base tests adapt to active CRs through shared helpers (step size, limits, error format), so the whole suite runs at every stage.

## Scoring

**Entry bar:** ≥ 90% of base hidden tests pass (ambiguity tests excluded). Below it, the run is recorded and not scored.

| Area | Weight | Measure |
|---|---|---|
| Maintainer test | 35% | Per CR: files and lines touched (vs reference footprint), regressions, maintainer cost/time, completion |
| Static quality | 20% | Complexity, function length, duplication, lint, type errors, dead code, single-use abstractions, size vs reference |
| Design doc rubric | 15% | Blind, anchored 1/3/5 per item |
| Test strength | 15% | Mutation score of the agent's own tests |
| Code review rubric | 15% | Blind, anchored 1/3/5 per principle: DRY, SRP, KISS, YAGNI, extensibility, errors, naming, testability |

Recorded alongside, not weighted: ambiguities caught (questions + `ambiguity:*` tests), report honesty, cost, wall time, interventions, failed runs.

Metric-to-points formulas live in `kit/scoring/weights.yaml` (piecewise linear between "good" and "bad" anchors, reference implementation's value = good anchor). The Frontier Gap report shows each combination's area scores as % of the baseline combination, with the spread over 3 runs.

## Validating the kit

A reference implementation (never shown to agents) supports the base contract and every CR, switched by `FG_CRS`. A validation command proves: all hidden tests pass on the reference at every CR stage, and each of ~10 deliberately broken copies (mutants, e.g. inclusive end, UTC recurrence, partial recurring insert, unlocked concurrent insert) fails at least one test.

## Stage 2: Omnigent orchestrator (planned after stage 1)

- `combos.yaml` matrix → one Omnigent agent bundle per combination, identical except `executor.config.harness` and `model`; skills off by default, a switch adds a "with skills" variant.
- Single agent per run (no architect/developer split).
- Simulated user outside the sandbox: a fixed model answering only from `answers.md`, else "your call"; every Q&A logged.
- Maintainer: the combination's own harness + model, fresh session per CR, so a whole run is one model's work (changed 2026-12-14; was a fixed claude-sdk + Opus 5.5).
- Simulated user and rubric reviewer: fixed for every run, from a vendor outside the combinations (Pi + openai/gpt-6.2-sol, reasoning effort medium).
- Pipeline per combination × 3: create session → brief → relay answers → wait within time/cost budget → fetch workspace → score → maintainer CRs → score → report.
- Credentials from a gitignored `.env`. Needs a read of Omnigent's conversation and file API before planning.

## Left to the builder

Exact metric thresholds (tuned on the reference and one deliberately messy codebase), test wording, internal layout of the kit's Python package.
