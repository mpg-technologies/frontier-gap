# Frontier Gap stage 2: Omnigent orchestrator — design

Date: 2026-12-14 · Status: draft for approval (builder check done) · Builds on: `2026-12-13-frontier-gap-design.md` (stage 1)

## Intent

Stage 1 can score any finished workspace, but each run is done by hand: start a session, answer questions from
`answers.md`, copy files, run the maintainer CRs, collect a rubric. That costs hours per run, and the person's
answers and nudges drift between runs. Stage 2 automates the whole pipeline through Omnigent, so that
`python -m fg run --combo pi-deepseek --runs 3` produces three scored run directories with no human in the loop,
and **every combination is driven exactly the same way**. The fairness of the eval rests on that sameness.

## Goals

- One command runs a combination N times end to end: build → freeze → score build → maintainer CR1–5 → rubric →
  scorecard. `fg report` (stage 1) then compares combinations.
- The kit is self-contained apart from a running Omnigent: it owns every agent config it uses and installs them
  through the API; it reaches Omnigent only by URL plus its own machine-client credentials.
- Every model call (builder, simulated user, maintainer, reviewer) runs inside Omnigent, so cost is recorded there
  and no model API key ever reaches the kit.
- Agent-written code runs only inside throwaway Podman containers (scoring) or Omnigent sandboxes (agents), never
  on the host.
- A run interrupted at any step resumes from the last completed step.
- Everything the orchestrator decided is logged: each question and the answer given, each nudge, each budget stop.

## Non-goals

- Running combinations in parallel (sequential is enough for 3 runs × a few combos; may come later).
- Changing stage 1 scoring weights, formulas, tests or rubrics (only the additive recorded fields above).
- Adding OpenCode to the sandbox image (an agent-poc change; until then `fg doctor` reports that combo unavailable).
- A UI. Output is files under `runs/` and the stage 1 report.

## Anti-goals

- Any per-combination special-casing in the driver (different prompts, nudges, timeouts or retries for one combo).
  Combos differ only in `harness`, `model` and an explicit `skills` switch.
- The simulated user leaking answers: it must answer only A1–A5 verbatim, and only when asked.
- Treating a run that ran out of budget or crashed as "not happened": it is recorded and counted as a failed run.
- Storing or printing secrets (tokens, client secret) anywhere in `runs/` or logs.

## Approaches

1. **Kit-side driver (chosen).** `fg run` is plain Python in the kit that calls Omnigent's HTTP API: installs agents,
   creates sessions, uploads files, watches turns, relays questions to a simulated-user session, downloads
   workspaces, and runs stage 1 scoring in a container. Deterministic, testable against a fake Omnigent, identical
   for every combo. Costs more kit code (est. 600–900 lines plus tests).
2. Omnigent workflow (`/v1/workflows`). Less kit code, but ties the eval to an unexplored Omnigent feature, is hard to
   test, and makes identical handling across combos harder to guarantee.
3. An orchestrator agent (rejected): makes the eval's own control flow model-dependent.

## What the spike established (2026-12-14)

- Auth: OAuth client-credentials (`POST /oauth/token`, basic auth) → bearer token, scope `sessions`, 1 h TTL. The
  machine sub (`fg-eval@poc.local`) must be a registered (invited, password-set) non-admin member, or sessions fail
  with "no active account owner".
- Agents: `POST /v1/agents` with multipart part `bundle` = gzipped tar containing `config.yaml`; re-posting the same
  name bumps its version. Delete refuses while sessions use it (`force=true` overrides).
- Sessions: `POST /v1/sessions {agent_id, host_type:"managed", title}` → one OpenShell sandbox per session; message
  via `POST /v1/sessions/{id}/events`; state via `GET /v1/sessions/{id}?include_items=true` (`status`
  idle/running/failed, `items`, `total_cost_usd`, `usage_by_model`, `last_task_error`); `{"type":"interrupt"}` stops a turn.
- Files: environment `default`, root `/sandbox/workspace`. Write: `PUT …/filesystem/<path>` with JSON
  `{"content": "<text>"}` (creates parents). Read: `GET …/filesystem/<path>?download=true` (raw bytes). List:
  `GET …/filesystem/<dir>` (paged list of entries with `type` file/dir).
- Pi needs: bare OpenRouter model ids (`deepseek/deepseek-chat`), and an `os_env` block or it has no shell tool —
  without one DeepSeek invented a tool result rather than saying it could not run the command.
- Not yet verified: claude-sdk + Opus 5.5 through OpenRouter; binary file upload. The baseline and all three roles
  depend on the first, so the plan's first task is a live check of it (likely to pass: the user's own
  `mpg-developer` agent already runs claude-sdk through OpenRouter). If it fails, work stops and the fallback
  provider is decided with the user before any driver code is written.

## Configuration (kit-owned)

```
kit/omnigent/
  combos.yaml            # the matrix
  builder.yaml.tmpl      # one builder agent per combo, rendered from this template
  agents/fg-simuser/config.yaml
  agents/fg-maintainer/config.yaml
  agents/fg-reviewer/config.yaml
kit/containers/scorer/Containerfile
```

`combos.yaml`:

```yaml
baseline: claude-opus
defaults: {max_minutes: 90, max_cost_usd: 15}
combos:
  claude-opus:   {harness: claude-sdk, model: anthropic/claude-opus-5.5}
  pi-deepseek:   {harness: pi,         model: deepseek/deepseek-chat}
  opencode-deepseek: {harness: opencode, model: deepseek/deepseek-chat}
maintainer: {max_minutes: 45, max_cost_usd: 8}   # per CR; harness and model are the combo's own (changed 2026-12-14)
roles:            # fixed across every run; budgets are per session
  simuser:    {harness: pi, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_cost_usd: 2}
  reviewer:   {harness: pi, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_minutes: 20, max_cost_usd: 3}
```

Builder agents are named `fg-build-<combo>`; all render from one template with the same short system prompt
(the task itself arrives as the first message), the same `os_env` block, and no skills. *(My call: the
"with skills" variant from the stage 1 design is out of scope for this stage; a `skills` key in `combos.yaml`
is rejected by config validation until a later stage defines which skills and how they are installed.)*
The agent config hash is recorded in each run's `meta.yaml`, so a later config change is visible in results.

Credentials, in the kit's gitignored `.env`: `FG_OMNIGENT_URL` (default `http://127.0.0.1:3003`),
`FG_OMNIGENT_CLIENT_ID`, `FG_OMNIGENT_CLIENT_SECRET`. Optional `FG_PODMAN_CONNECTION`.

## Commands

- `fg doctor` — preflight, each check pass/fail with a fix hint: `.env` present; token obtainable; `/health` 200;
  agent install works (install + delete a probe agent); per combo, whether its harness is available in the sandbox
  image (opencode: unavailable today); Podman reachable and the scorer image built (offers the build command);
  `--deep` additionally runs a one-message session per combo and role (proves model routing, costs a few cents).
- `fg agents sync` — install/update all kit agents from config; idempotent (skips when the hash is unchanged).
- `fg run --combo X [--runs 3] [--from-step S]` — starts N new runs `runs/X/<next free numbers>`, each through the
  pipeline below; first resumes any run directory of that combo whose `state.json` lacks `done`. `--runs 3`
  means 3 attempts: a failed run is never replaced by a re-roll. *(My call, from the anti-goal.)*
- `fg run-step <run_dir> <step>` — re-run one step (for debugging); same code path.
- Stage 1 commands unchanged; `fg score` / `fg report` consume the outputs.

## Pipeline per run (`runs/<combo>/<n>/`)

Each step writes its outputs and then records itself in `state.json`; a resumed run skips completed steps.
Inside a step that drives a session, `state.json` also holds the session id(s), the step's start time and the
turn-loop counters (nudges, phase, Q&A so far), so a resume **reattaches** to the live session instead of starting
over. If that session no longer exists, the step ends as `crashed` (never silently re-run). Wall-time budgets
count from the recorded start time, outages included. *(My call.)*

1. **build** — create a session for `fg-build-<combo>`; upload `brief.md` and `contract.md` to the workspace root;
   send `agent-prompt.md`. Then the **turn loop** (below) until the agent reports done or a budget stops it.
   Outputs: `transcript.json` (session items), `qa.jsonl`, `report.md` (final assistant message), build fields in
   `meta.yaml`.
2. **fetch** — download the workspace tree to `workspace/` (excluding `.venv`, `.fg-venv`, `node_modules`,
   `__pycache__`, `.git`, `.pytest_cache`; files over 2 MB skipped and logged), then `git init` and commit
   "agent build". The builder session and its sandbox are deleted after a successful fetch.
3. **score-build** — in the scorer container: `fg test`, `fg quality`, `fg mutation` → `tests.json`,
   `quality.json`, `mutation.json`. Below the entry bar: mark the run `not_scored`, skip to step 6.
4. **maintain** — for CR1..CR5 in order: fresh `fg-maintainer` session; upload the current workspace (text files,
   same exclusions; non-UTF-8 files skipped and logged); send `maintainer-prompt.md` with `{change_request}` =
   `changes/CRn.md`; turn loop with no simulated user (any question gets the fixed line "Do not ask questions;
   decide and note it in docs/design.md."); fetch back; commit "CRn"; `fg footprint` in the container →
   `footprint-CRn.json`; maintainer cost/minutes per CR into `meta.yaml` `maintainer:`. A CR that hits its budget is
   still fetched, committed and measured.
5. **review** — fresh `fg-reviewer` session; upload the "agent build" commit's files with `report.md`,
   transcripts and any harness-identifying files removed (`AGENTS.md`, `CLAUDE.md`, `.claude/`, `.pi/`,
   `.opencode/`); upload `kit/rubrics/design.md`, `code.md` and the template; ask it to write `rubric.yaml`. Fetch
   it, validate (every item an integer 1–5); one retry with the validation error; still invalid → area incomplete.
   The reviewer also gets `tests.json`'s summary and `report.md` in a *separate second message* to fill
   `honest_report: true|false` (kept out of the blind scoring pass).
6. **score** — `fg score` → `card.json`; `state.json` gets `done`.

## Builds that end early

A build that ends as `budget`, `stalled` or `crashed` still goes through fetch and score-build. If it passes the
entry bar it is scored like any other run (decided by the user, 2026-12-14): the eval measures the code produced,
and budget use is reported separately. Its `outcome` is recorded in `meta.yaml`. A small additive change to stage 1
carries it through: `fg score` copies `outcome` (and `asked`, `late_questions`, `tool_calls`) into the
scorecard's recorded fields, and `fg report` shows each combo's outcomes (e.g. "3 runs: 2 done, 1 budget") next to
its scores. Weights and scoring formulas are unchanged.

## The turn loop

Used by build, maintain and review. Maintain uses the same simulated user to classify each idle turn (phase
`maintain`): questions get the fixed "Do not ask questions…" line, unfinished turns the same nudge rule, and
`finished` ends the CR. Review ends when `rubric.yaml` exists in its workspace, with the same nudge rule.
*(My call: one end-of-turn rule for every session the kit drives, so no codebase is maintained differently.)*

Polls `GET /v1/sessions/{id}` every 5 s. When `status` goes from running back to idle, the turn has ended; the
loop takes the last assistant message and decides:

- `failed` → record `last_task_error`, end the step as `crashed`.
- Budget (`max_minutes` wall time from step start, `max_cost_usd` from `total_cost_usd`) exceeded → send
  `interrupt`, end as `budget`.
- Otherwise (build step only) ask the **simulated user**: one `fg-simuser` session per run, reused across turns.
  It receives the builder's last message plus the phase (`design` if the workspace has no `.py` files outside
  `docs/`, else `build`) and returns JSON:
  `{"questions": [{"text": "...", "match": "A2" | null}, ...], "finished": true|false}`. The model only classifies;
  the kit writes every reply. *(Changed from a flat `matched` list after review: per-question matches are needed
  to know when the fallback line is due.)*
  - Questions in the design phase → reply with the matching `answers.md` lines verbatim (assembled by the kit from
    `questions[].match`, not written by the model), plus the fallback line once if any question has `match: null`.
    An A asked again in a later turn is answered again, verbatim.
  - Questions in the build phase → the fallback line only; logged as `late_questions`.
  - No questions and `finished: true` and `run.sh` exists → done.
  - No questions, not finished → nudge with the fixed line "Continue until the service is built and its tests
    pass, then give your final report." Counted in `interventions`. After 3 nudges → end as `stalled`.
  - Unparseable simuser output → one retry; then treat as "no questions, not finished".

`qa.jsonl` gets one line per turn: phase, builder message hash and excerpt, simuser JSON, reply sent.
`meta.yaml` gets `questions` (count), `asked` (which A's), `late_questions`, `interventions`, `outcome`
(done/budget/stalled/crashed), `cost_usd` (builder session only; simuser cost recorded separately as
`simuser_cost_usd`), `minutes`, `tool_calls` (count of function calls in the transcript — a run with zero is
flagged `no_tools`), session ids, agent config hashes.

## Scorer container

Image `localhost/fg-scorer:<kit version>` from `kit/containers/scorer/Containerfile`: Python 3.12, `uv`, the kit's
`fg` package and pinned analysers baked in. Per scoring call: `podman run --rm` with the run directory mounted
read-write and the kit read-only, default network (needed for `uv pip install -r requirements.txt` of the agent's
app), no host env or credentials passed in, memory and CPU limits, and a wall-clock timeout. It runs exactly the
stage 1 command line, so manual and automated scoring produce identical files.

## Errors and safety

- Omnigent unreachable mid-run → retry with backoff for up to 5 min, then stop the process with the run left
  resumable (state saved); `fg run` reattaches later, and the outage counts against the wall-time budget.
- Token expiry → refresh transparently.
- Every session the kit creates is titled `fg:<combo>:<n>:<step>` so leftovers are identifiable; `fg doctor
  --cleanup` lists and (on confirmation) deletes stale `fg:` sessions.
- Secrets are read from `.env` only, held in memory, never logged; logs redact `Authorization`.

## Testing

- A fake Omnigent (in-process FastAPI app implementing the endpoints above with scripted agent turns) drives
  driver tests: happy path, design-phase questions → verbatim answers, build-phase questions, nudges and stall,
  budget interrupt, failed session, resume after each step, file exclusions and size cap, non-UTF-8 skip.
- Scorer container calls go through one function that tests replace with a local runner.
- A live smoke test (`fg doctor --deep`, marked and skipped by default) against the real server.

## Left to the builder

Internal module layout (`fg/omnigent/…`), poll interval tuning, exact Containerfile, simuser prompt wording (must
include the answer sheet's "match by meaning" rule and the JSON schema), reviewer prompt wording, exact
`fg doctor` output format.
