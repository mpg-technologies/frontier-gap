# Frontier Gap Stage 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `python -m fg run --combo X --runs N` drives a harness+model combination through Omnigent end to end
(build → fetch → score build → maintainer CR1–5 → blind review → scorecard) with no human in the loop.

**Architecture:** A new subpackage `fg/omnigent/` holds the driver: config loading, an HTTP client for Omnigent,
workspace sync, the simulated-user classifier, one turn loop shared by every session the kit drives, the scorer
container wrapper, and the pipeline with resumable `state.json`. Stage 1 commands are reused unchanged except for
additive recorded fields in `fg score` / `fg report`. All driver tests run against an in-process fake Omnigent.

**Tech Stack:** Python 3.12, httpx (sync), FastAPI + starlette `TestClient` (fake Omnigent), PyYAML, pytest,
Podman (scorer container), uv.

**Spec:** `docs/superpowers/specs/2026-12-14-frontier-gap-stage2-design.md` (stage 1:
`docs/superpowers/specs/2026-12-13-frontier-gap-design.md`)

## Global Constraints

- Branch `feat/stage2-orchestrator`; each task is test-driven and ends in a commit; commits end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Combos differ only in `harness` and `model`; no per-combo branches in driver code.
- Credentials only from the kit's gitignored `.env`: `FG_OMNIGENT_URL` (default `http://127.0.0.1:3003`),
  `FG_OMNIGENT_CLIENT_ID`, `FG_OMNIGENT_CLIENT_SECRET`; optional `FG_PODMAN_CONNECTION`. Never logged, never
  written under `runs/`; logs redact `Authorization`.
- Session titles: `fg:<combo>:<n>:<step>` (step = `build`, `simuser`, `CR1`…`CR5`, `review`).
- Agent names: `fg-build-<combo>`, `fg-simuser`, `fg-maintainer`, `fg-reviewer`.
- Fixed texts (exact):
  - FALLBACK = `Your call — decide, and note the decision in docs/design.md.`
  - NO_QUESTIONS = `Do not ask questions; decide and note it in docs/design.md.`
  - NUDGE = `Continue until the service is built and its tests pass, then give your final report.`
  - Maintainer nudge = `Continue until the change request is done and the test suite passes, then give your short report.`
  - Reviewer nudge = `Continue until rubric.yaml is written to the workspace root.`
- Limits: poll every 5 s; 3 nudges then `stalled`; Omnigent unreachable → retry with backoff up to 5 min;
  fetched files over 2 MB skipped; fetch/upload exclusions `.venv`, `.fg-venv`, `node_modules`, `__pycache__`,
  `.git`, `.pytest_cache`; review upload additionally drops `AGENTS.md`, `CLAUDE.md`, `.claude/`, `.pi/`,
  `.opencode/`, `report.md`.
- Budgets (defaults in `combos.yaml`): builder 90 min / $15; maintainer per CR 45 min / $8; reviewer 20 min / $3;
  simuser $2 per run.
- Outcomes: `done`, `budget`, `stalled`, `crashed`. Every outcome still proceeds to fetch and scoring.
- Agent-written code runs only in Omnigent sandboxes or the scorer container, never on the host.

## Review Focus

1. **OAuth token expires mid-build** (1 h TTL, builds up to 90 min): the client refreshes on expiry or a 401 and
   retries once, without the run noticing (Task 3 test `test_refreshes_expired_token`).
2. **Simulated user wraps its JSON in a ```json fence or adds prose around it**: parsing extracts the first JSON
   object; only truly unparseable output triggers the retry (Task 5 test `test_parse_tolerates_fences_and_prose`).
3. **Workspace paths with spaces or non-ASCII, binary files, symlinks**: paths are URL-encoded; binary/oversize
   files are skipped and logged, never crash the fetch (Task 4 tests `test_paths_are_encoded`,
   `test_skips_binary_and_large`).
4. **`fg run` killed during fetch**: resume deletes the partial `workspace/` and fetches again, so no half-copied
   tree is committed as the agent build (Task 8 test `test_resume_refetches_partial_workspace`).
5. **Secret leakage into run files**: no file under a run directory contains the client secret or a bearer token
   (Task 8 test `test_no_secrets_in_run_dir`).

---

### Task 1: Gate — claude-sdk + Opus 5.5 works through OpenRouter

No code is committed. This proves the baseline and all three roles can run before driver code is written.

- [ ] **Step 1:** Using a throwaway spike helper, `spike/omni.py`, kept outside the repo (token,
  `client()`, `bundle()`), install agent `fg-gate-opus`: `harness: claude-sdk`, `model: anthropic/claude-opus-5.5`,
  with the same `os_env` block as the spike's Pi agent; create a managed session; send
  "Run `python3 --version` in the shell and reply with only its output, then the word DONE."
- [ ] **Step 2:** Expected: status returns to `idle`, last assistant text contains `Python 3.` and `DONE`, a
  `function_call` item exists, `total_cost_usd` > 0, `usage_by_model` has the Opus model. Repeat with
  `anthropic/claude-sonnet-5.5` (simuser model) — same expectations except no tool call is required.
- [ ] **Step 3:** Delete both sessions and the agent (`force=true` if needed). Record the result and both model ids
  in the ledger. **If either fails: stop and ask the user** for the fallback provider (spec, "What the spike
  established").

### Task 2: Kit config and loader

**Files:** Create `kit/omnigent/combos.yaml`, `kit/omnigent/builder.yaml.tmpl`,
`kit/omnigent/agents/{fg-simuser,fg-maintainer,fg-reviewer}/config.yaml`, `fg/omnigent/__init__.py`,
`fg/omnigent/config.py`, `tests/test_omni_config.py`.

**Interfaces:**
- Produces: `@dataclass Budget(max_minutes: float | None, max_cost_usd: float | None)`;
  `@dataclass Role(name: str, harness: str, model: str, budget: Budget)`;
  `@dataclass KitConfig(baseline: str, combos: dict[str, Role], roles: dict[str, Role])` — combo roles are named
  `fg-build-<combo>`; role keys `simuser`, `maintainer`, `reviewer` named `fg-<key>`.
- Produces: `load_config(path: Path = KIT / "omnigent" / "combos.yaml") -> KitConfig` (raises `ConfigError`).
- Produces: `agent_config(role: Role) -> str` (the `config.yaml` text to install) and
  `config_hash(text: str) -> str` (sha256 hex, first 12 chars).

`combos.yaml` content is the spec's block verbatim. Builder template: `spec_version: 1`, name, description,
`executor: {type: omnigent, config: {harness}, model}`, `os_env: {type: caller_process, cwd: ., sandbox: {type:
none}}`, and a short `prompt` ("You are a software engineer working in this workspace. Follow the user's
instructions exactly."). Role configs use the same shape; the simuser has no `os_env` and its prompt is written in
Task 5 (placeholder here, filled there).

- [ ] **Step 1: Write failing tests** in `tests/test_omni_config.py`:
  `test_loads_kit_combos` (baseline `claude-opus`; `pi-deepseek` → harness `pi`, model `deepseek/deepseek-chat`,
  budget 90/15; maintainer budget 45/8; reviewer 20/3; simuser cost 2),
  `test_rejects_skills_key` (a combo with `skills: true` → `ConfigError` mentioning `skills`),
  `test_rejects_missing_model`, `test_rejects_unknown_baseline`,
  `test_builder_configs_differ_only_in_harness_model_name` (render two combos, diff the parsed YAML: only
  `name`, `executor.config.harness`, `executor.model` differ; both have `os_env`),
  `test_hash_changes_with_config`.
- [ ] **Step 2:** `uv run pytest tests/test_omni_config.py -q` → FAIL (module missing).
- [ ] **Step 3:** Implement `fg/omnigent/config.py` and the kit files.
- [ ] **Step 4:** Same command → all pass; `uv run pytest -q` → whole suite green.
- [ ] **Step 5:** Commit `feat(stage2): kit-owned Omnigent agent config and loader`.

### Task 3: Omnigent client and fake server

**Files:** Create `fg/omnigent/client.py`, `tests/fake_omnigent.py`, `tests/test_omni_client.py`.

**Interfaces:**
- Produces: `class OmnigentUnavailable(Exception)`, `class OmnigentError(Exception)` (carries status + body, never
  headers).
- Produces: `class OmnigentClient(base_url: str, client_id: str, client_secret: str, http: httpx.Client | None = None,
  retry_for_s: float = 300, sleep=time.sleep, now=time.time)` with methods:
  `install_agent(config_yaml: str) -> str` (agent id), `delete_agent(agent_id: str, force: bool = False) -> None`,
  `list_agents() -> list[dict]`, `create_session(agent_id: str, title: str) -> str`,
  `send_message(session_id: str, text: str) -> None`, `interrupt(session_id: str) -> None`,
  `get_session(session_id: str) -> dict` (with items), `delete_session(session_id: str) -> None`,
  `list_sessions() -> list[dict]` (`visibility=mine`, all pages), `write_file(session_id: str, path: str, text: str)
  -> None`, `read_file(session_id: str, path: str) -> bytes`, `list_dir(session_id: str, path: str = "") ->
  list[dict]` (all pages; entries have `path`, `type`, `bytes`), `health() -> bool`.
  Classmethod `from_env(env_file: Path = KIT_ROOT / ".env") -> OmnigentClient`.
- Produces: `tests.fake_omnigent.FakeOmnigent` — a FastAPI app with an in-memory store implementing every route
  above (paths and shapes as in the spec's spike section), `/oauth/token` (checks basic auth, issues tokens with a
  settable TTL), and scripting hooks: `fake.script(agent_name, turns: list[Callable[[FakeSession, str], None]])`
  where each callable runs when a user message arrives and may append assistant messages, function calls, files,
  cost, or set status `failed`; `fake.client()` returns a starlette `TestClient` to pass as `http`.

Wire formats (from the spike): token `POST /oauth/token` form `grant_type=client_credentials`, basic auth; install
multipart part `bundle` = gzipped tar holding `config.yaml`; message body
`{"type":"message","data":{"role":"user","content":[{"type":"input_text","text":...}]}}`; interrupt
`{"type":"interrupt"}`; files under `/v1/sessions/{id}/resources/environments/default/filesystem/{path}`, write
body `{"content": text}`, read with `?download=true`. Requests send `Origin: <base_url>`. Paths are URL-encoded
per segment.

- [ ] **Step 1: Write failing tests:** `test_install_and_session_roundtrip`, `test_message_shape`,
  `test_file_write_read_list` (nested dir listing via paging), `test_refreshes_expired_token` (TTL 1 s, advance
  fake clock, next call succeeds with a new token), `test_retries_401_once`,
  `test_unreachable_raises_after_retry_window` (http transport raising `ConnectError`; fake `now`/`sleep`; raises
  `OmnigentUnavailable` after 300 s of simulated time, sleeping with backoff), `test_error_has_no_secret`
  (`str(err)` contains neither the secret nor `Bearer`), `test_paths_are_encoded` (path `a b/é.txt` round-trips).
- [ ] **Step 2:** Run `uv run pytest tests/test_omni_client.py -q` → FAIL.
- [ ] **Step 3:** Implement the client and the fake.
- [ ] **Step 4:** Same command → pass; full suite green.
- [ ] **Step 5:** Commit `feat(stage2): Omnigent client with token refresh and retry; fake server for tests`.

### Task 4: Workspace sync

**Files:** Create `fg/omnigent/workspace.py`, `tests/test_omni_workspace.py`.

**Interfaces:**
- Consumes: `OmnigentClient.write_file/read_file/list_dir`.
- Produces: `EXCLUDE_DIRS`, `REVIEW_EXCLUDE` (constants from Global Constraints), `MAX_FILE_BYTES = 2_000_000`.
- Produces: `list_files(client, session_id) -> list[str]` (recursive, relative paths, exclusions applied).
- Produces: `download_tree(client, session_id, dest: Path) -> list[str]` — writes files under `dest`, returns a
  log of skipped files (`"<path>: too large"`), never follows symlinks out of `dest`.
- Produces: `upload_tree(client, session_id, src: Path, exclude: frozenset[str] = frozenset()) -> list[str]` —
  text files only; returns skips (`"<path>: not UTF-8"`); exclusions match any path segment or exact relative path.
- Produces: `has_code(client, session_id) -> bool` — any `.py` file outside `docs/`.

- [ ] **Step 1: Write failing tests** (against `FakeOmnigent`): `test_download_excludes_dirs`,
  `test_skips_binary_and_large` (a 2.1 MB file skipped and logged; a non-UTF-8 file skipped on upload),
  `test_upload_review_exclusions` (`AGENTS.md`, `.claude/x`, `report.md` not uploaded), `test_has_code`
  (only `docs/x.py` → False; `app/main.py` → True), `test_download_rejects_path_escape` (entry `../evil` is
  skipped).
- [ ] **Step 2:** `uv run pytest tests/test_omni_workspace.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass; full suite green.
- [ ] **Step 5:** Commit `feat(stage2): workspace upload/download with exclusions and size limits`.

### Task 5: Simulated user

**Files:** Create `fg/omnigent/simuser.py`, `tests/test_omni_simuser.py`; modify
`kit/omnigent/agents/fg-simuser/config.yaml` (its prompt).

**Interfaces:**
- Produces: `FALLBACK`, `NO_QUESTIONS`, `NUDGE`, `MAINTAINER_NUDGE`, `REVIEWER_NUDGE` (exact texts, Global
  Constraints).
- Produces: `parse_answers(path: Path = KIT / "task" / "answers.md") -> dict[str, str]` — `{"A1": <answer text
  without surrounding quotes>, …}` from the table's last column.
- Produces: `@dataclass Question(text: str, match: str | None)`;
  `@dataclass Classification(questions: list[Question], finished: bool)`.
- Produces: `classify_request(agent_message: str, phase: str) -> str` — the message sent to the simuser session:
  phase (`design`/`build`/`maintain`), the agent message, the A1–A5 topics (the "agent asks about" column, never
  the answers), the "match by meaning" rule, and the JSON schema
  `{"questions": [{"text": ..., "match": "A1".."A5" | null}], "finished": bool}`.
- Produces: `parse_classification(text: str) -> Classification | None` — first JSON object in the text (fenced or
  not); `None` if absent, malformed, or a `match` outside A1–A5/null.
- Produces: `compose_reply(c: Classification, phase: str, answers: dict[str, str]) -> str | None` — design: the
  matched answers verbatim in A-order, deduplicated, one per line, then FALLBACK once if any `match` is null;
  build: FALLBACK; maintain: NO_QUESTIONS; no questions → `None` (the turn loop decides done vs nudge).

The simuser agent's prompt says: you classify a developer's message; you never answer it; output only the JSON.
It is never shown `answers.md` (only topics), so it cannot leak answers.

- [ ] **Step 1: Write failing tests:** `test_parse_answers_reads_all_five` (A2 == `No, back-to-back meetings are
  fine. They don't clash.`), `test_design_reply_is_verbatim_and_ordered` (matches A3, A1 → A1 text then A3
  text), `test_fallback_added_once_for_unmatched` (two null questions → FALLBACK appears once),
  `test_duplicate_match_answered_once`, `test_build_phase_gets_fallback_only`, `test_maintain_gets_no_questions`,
  `test_no_questions_returns_none`, `test_parse_tolerates_fences_and_prose`, `test_parse_rejects_bad_match`
  (`"A9"` → None), `test_request_never_contains_answers` (no answer text from `parse_answers()` appears in
  `classify_request(...)`).
- [ ] **Step 2:** `uv run pytest tests/test_omni_simuser.py -q` → FAIL.
- [ ] **Step 3:** Implement; write the simuser prompt.
- [ ] **Step 4:** Pass; full suite green.
- [ ] **Step 5:** Commit `feat(stage2): simulated-user classifier with verbatim answers`.

### Task 6: The turn loop

**Files:** Create `fg/omnigent/turnloop.py`, `tests/test_omni_turnloop.py`.

**Interfaces:**
- Consumes: client (Task 3), `has_code`/`list_files` (Task 4), simuser functions (Task 5), `Budget` (Task 2).
- Produces: `@dataclass LoopState(session_id: str, started_at: float, nudges: int = 0, phase: str = "design",
  items_seen: int = 0, qa: list[dict] = field(default_factory=list), questions: int = 0, asked: list[str] =
  field(default_factory=list), late_questions: int = 0, simuser_session_id: str | None = None)` with
  `to_dict()` / `from_dict()`.
- Produces: `class Policy(Protocol)`: `kind: str` (`build`|`maintain`|`review`), `nudge_text: str`,
  `is_finished(client, state, c: Classification | None) -> bool`.
  Implementations: `BuildPolicy` (finished = simuser `finished` and `run.sh` exists in the workspace),
  `MaintainPolicy` (finished = simuser `finished`), `ReviewPolicy` (finished = `rubric.yaml` exists; no simuser
  call).
- Produces: `drive(client, state: LoopState, policy: Policy, budget: Budget, classifier: Callable[[str, str],
  Classification | None], save: Callable[[LoopState], None], answers: dict[str, str], now=time.time,
  sleep=time.sleep, poll_s: float = 5) -> str` returning the outcome.

Turn-end detection: a turn has ended when `status` is `idle` and the session has more items than
`state.items_seen` and the newest item is an assistant message or an error; `status == "failed"` ends it as
`crashed`. Before handling a turn, update `items_seen` and call `save(state)`. Budget checked every poll:
`now() - started_at > max_minutes*60` or `total_cost_usd > max_cost_usd` → `interrupt`, outcome `budget`.
Per ended turn: phase = `design` until `has_code` is first true, then `build` (`maintain` for MaintainPolicy);
classification via `classifier(message, phase)` (Review skips it); a `None` classification is retried once, then
treated as `Classification([], False)`; reply = `compose_reply`; if reply → send it; elif finished → `done`; else
send `policy.nudge_text`, `nudges += 1`, and after the 3rd nudge without progress → `stalled`. Design-phase
questions add to `questions` and `asked`; build-phase questions add to `late_questions`. Every turn appends to
`qa` (phase, message excerpt ≤ 500 chars, sha256 of message, classification, reply).

The real `classifier` (built in Task 8) sends `classify_request` to the simuser session and parses its last
assistant message; the simuser session's own budget is checked there.

- [ ] **Step 1: Write failing tests** (FakeOmnigent scripts, fake clock, `sleep` advancing the clock):
  `test_happy_path_build` (turn 1 asks about back-to-back → reply == A2 text; turn 2 writes `app.py` + `run.sh`
  and finishes → `done`, `asked == ["A2"]`), `test_build_phase_question_gets_fallback`
  (`late_questions == 1`), `test_nudges_then_stalled` (three unfinished turns → three NUDGE messages, then
  `stalled`), `test_wall_budget_interrupts` (outcome `budget`, interrupt sent), `test_cost_budget_interrupts`,
  `test_failed_session_is_crashed`, `test_unparseable_classification_retried_then_nudged`,
  `test_initial_idle_is_not_a_turn_end` (session idle with only the user message → keeps polling),
  `test_review_policy_finishes_on_rubric_file`, `test_state_saved_before_each_reply` (save called with
  `items_seen` updated before the reply is sent), `test_resume_continues_counters` (LoopState from_dict with
  `nudges=2` → next unfinished turn ends `stalled`).
- [ ] **Step 2:** `uv run pytest tests/test_omni_turnloop.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass; full suite green.
- [ ] **Step 5:** Commit `feat(stage2): shared turn loop with budgets, nudges and simulated user`.

### Task 7: Scorer container

**Files:** Create `kit/containers/scorer/Containerfile`, `fg/omnigent/scorer.py`, `tests/test_omni_scorer.py`.

**Interfaces:**
- Produces: `SCORER_IMAGE = "localhost/fg-scorer:" + fg.__version__` (add `__version__ = "0.2.0"` to
  `fg/__init__.py`).
- Produces: `podman_argv(fg_args: list[str], run_dir: Path, kit_root: Path, connection: str | None) -> list[str]`
  — `podman [--connection C] run --rm --memory 4g --cpus 2 -v <kit_root>:/kit:ro -v <run_dir>:/run:rw -w /kit
  SCORER_IMAGE python -m fg <fg_args>`; paths inside `fg_args` refer to `/run/...`; no `-e` except
  `UV_CACHE_DIR=/tmp/uv`.
- Produces: `run_fg(fg_args: list[str], run_dir: Path, timeout_s: int = 3600, runner=subprocess.run) -> int`
  (exit code; `TimeoutExpired` → kills via `podman rm -f` of a `--name fg-score-<uuid>` container, returns 124).
- Produces: `build_image(connection: str | None) -> int` and `image_exists(connection) -> bool`.

Containerfile: `python:3.12-slim`, install `git`, `uv` (pinned), the kit's Python deps from `pyproject.toml`/
`uv.lock`, and pre-fetch the pinned analysers that `fg/quality.py` runs via `uvx` (so scoring works offline except
for the agent's own requirements). The kit itself is mounted, not copied, so tests use the working tree.

- [ ] **Step 1: Write failing tests:** `test_argv_has_no_host_env_and_mounts` (no `-e` other than
  `UV_CACHE_DIR`; kit mounted `:ro`; run dir `:rw`; connection flag present only when given),
  `test_timeout_removes_container` (runner stub raising `TimeoutExpired` → a second call with `rm -f`; returns
  124).
- [ ] **Step 2:** `uv run pytest tests/test_omni_scorer.py -q` → FAIL.
- [ ] **Step 3:** Implement and write the Containerfile.
- [ ] **Step 4:** Pass. Then build for real: `uv run python -c "from fg.omnigent.scorer import build_image;
  raise SystemExit(build_image(None))"` → exit 0; and score the reference inside it:
  copy `kit/private/reference` to a scratch run dir `$S/workspace`, run `run_fg(["test", "/run/workspace", "--out",
  "/run/tests.json"], S)` → exit 0 and `tests.json` base 100%. Full suite green.
- [ ] **Step 5:** Commit `feat(stage2): scorer container for stage 1 commands`.

### Task 8: Pipeline and resumable state

**Files:** Create `fg/omnigent/pipeline.py`, `tests/test_omni_pipeline.py`.

**Interfaces:**
- Consumes: everything above.
- Produces: `STEPS = ["build", "fetch", "score-build", "maintain", "review", "score"]`.
- Produces: `class RunContext(run_dir: Path, combo: str, n: int, cfg: KitConfig, client: OmnigentClient,
  score_fn=run_fg, now=time.time, sleep=time.sleep)`; `run_pipeline(ctx: RunContext, from_step: str | None =
  None) -> dict` (final state); `run_step(ctx, step: str) -> None`; `next_run_numbers(combo_dir: Path, n: int) ->
  list[int]`; `unfinished_runs(combo_dir: Path) -> list[Path]`; `ensure_agents(client, cfg) -> dict[str, str]`
  (name → id; installs when missing or hash differs; hashes cached in `runs/.agents.json`).

`state.json`: `{"combo", "run", "steps": {<step or "CRn">: {"status": "running"|"done", "outcome"?, "loop"?:
LoopState.to_dict()}}, "not_scored": bool, "done": bool}` — written atomically (temp file + rename).

Step behaviour (spec "Pipeline per run"):
- **build:** create builder + simuser sessions (titles per Global Constraints), upload `brief.md`, `contract.md`,
  send `agent-prompt.md`, `drive(BuildPolicy)`. Write `transcript.json`, `qa.jsonl`, `report.md` (last assistant
  text), and `meta.yaml` fields: `combo, run, outcome, cost_usd` (builder session), `simuser_cost_usd, minutes,
  interventions` (= nudges), `questions, asked, late_questions, tool_calls` (function_call items), `no_tools`
  (tool_calls == 0), `sessions`, `agent_hashes`.
- **classifier** (passed to `drive`): sends `classify_request` to the simuser session, waits for its turn to end
  (same turn-end rule), parses its last assistant message. If the simuser session's `total_cost_usd` exceeds the
  simuser budget, or it fails, the classifier raises `SimuserFailed`; `drive` ends the step as `crashed` with that
  reason in `meta.yaml` `crash_reason`. Add `test_simuser_over_budget_crashes_step` to Step 1. The maintainer
  uses a fresh simuser session per CR (my call: keeps each CR independent, like the maintainer itself).
- **resume** with a `running` session step: `get_session`; 404 → outcome `crashed`; else `drive` with the saved
  LoopState.
- **fetch:** remove any existing `workspace/`, `download_tree`, `git init`, commit `agent build`; record skips in
  `meta.yaml` `fetch_skipped`; delete builder and simuser sessions.
- **score-build:** `test`, `quality`, `mutation` through `score_fn`; below entry bar (base pass rate < `entry_bar`
  from `weights.yaml`, or `startup_error`) → `not_scored: true`, skip maintain and review.
- **maintain:** for CR1..CR5 (substep keys `CR1`…): session `fg-maintainer`, `upload_tree(workspace)`, send
  `maintainer-prompt.md` with `{change_request}` replaced by `changes/CRn.md`, `drive(MaintainPolicy)` with the
  maintainer budget (classifier = a simuser session per CR), `download_tree` into a temp dir and replace the
  workspace files (keeping `.git`), commit `CRn`, `footprint` via `score_fn` with `--crs` = CRs so far,
  `meta.yaml` `maintainer: {CRn: {outcome, cost_usd, minutes}}`, delete the sessions.
- **review:** session `fg-reviewer`; upload the `agent build` commit's tree (via `git archive` to a temp dir) with
  `REVIEW_EXCLUDE`, plus `kit/rubrics/{design.md,code.md,rubric-scores.template.yaml}`; message 1 asks for
  `rubric.yaml` per the rubrics; `drive(ReviewPolicy)`; fetch and validate (every item in `weights.yaml`
  `rubric_items` an integer 1–5); invalid → one more message with the error, re-drive, re-validate; still invalid
  → leave `rubric.yaml` absent and record `rubric_error`. Message 2 sends `report.md` and the `tests.json`
  `by_tag` summary and asks for `honest_report: true|false` as the only line of its reply → `meta.yaml`.
- **score:** `fg score` (host; it reads JSON only) → `card.json`; `done: true`.

- [ ] **Step 1: Write failing tests** (FakeOmnigent with scripted builder/simuser/maintainer/reviewer turns; a
  `score_fn` stub writing fixture JSON): `test_full_pipeline_happy_path` (all files present: `transcript.json`,
  `qa.jsonl`, `report.md`, `meta.yaml`, `tests.json`, `footprint-CR1..5.json`, `rubric.yaml`, `card.json`;
  git log has `agent build`, `CR1`…`CR5`), `test_below_entry_bar_skips_maintain_and_review`,
  `test_budget_build_still_scored` (outcome `budget` in meta; score-build runs), `test_resume_after_each_step`
  (raise inside each step in turn, rerun → completes, no step's session created twice),
  `test_resume_reattaches_running_build`, `test_resume_missing_session_is_crashed`,
  `test_resume_refetches_partial_workspace`, `test_maintain_cr_budget_still_committed`,
  `test_review_invalid_then_retry`, `test_review_never_sees_identifying_files`, `test_no_secrets_in_run_dir`,
  `test_next_run_numbers_skips_existing`, `test_agents_reinstalled_on_hash_change`.
- [ ] **Step 2:** `uv run pytest tests/test_omni_pipeline.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass; full suite green.
- [ ] **Step 5:** Commit `feat(stage2): resumable run pipeline`.

### Task 9: Recorded outcome in scorecard and report

**Files:** Modify `fg/score.py`, `fg/report.py`, `tests/test_score.py`.

**Interfaces:**
- Produces: `score()`'s `recorded` gains `outcome`, `asked`, `late_questions`, `tool_calls`, `no_tools` from
  `meta.yaml` (None when absent). Weights and formulas unchanged.
- Produces: `report()` adds one line per combo: `Outcomes: 3 runs: 2 done, 1 budget` (counts in the order done,
  budget, stalled, crashed, unknown; omit zero counts), and flags `no_tools` runs.

- [ ] **Step 1: Write failing tests:** `test_recorded_includes_outcome_fields`,
  `test_report_lists_outcomes` (cards with outcomes done, done, budget → `3 runs: 2 done, 1 budget`),
  `test_stage1_cards_without_outcome_still_report` (no `outcome` → counted as unknown, no crash).
- [ ] **Step 2:** `uv run pytest tests/test_score.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass; full suite green; `uv run python -m fg validate` still OK.
- [ ] **Step 5:** Commit `feat(stage2): carry run outcome into scorecard and report`.

### Task 10: CLI — doctor, agents sync, run, run-step

**Files:** Modify `fg/cli.py`; create `fg/omnigent/doctor.py`, `tests/test_omni_cli.py`; modify `README.md`,
`docs/runbook.md` (new "Stage 2: automated runs" section: setup of the machine client and `.env`, `fg doctor`,
`fg run`, resuming, cleanup).

**Interfaces:**
- Produces: `doctor(client_factory, cfg, deep: bool = False, cleanup: bool = False, confirm=input) ->
  list[Check]` with `@dataclass Check(name: str, ok: bool, detail: str, fix: str | None)`. Checks in order:
  `.env` present with the three keys; token; `/health`; probe agent install + delete; per combo harness available
  (`opencode` → not ok, fix "add OpenCode to the agent-poc sandbox image"); Podman reachable; scorer image built
  (fix: the build command). `deep`: one-message session per combo and role, expecting a reply (sessions deleted).
  `cleanup`: lists `fg:` sessions, deletes them only if `confirm` returns `y`.
- Produces CLI: `fg doctor [--deep] [--cleanup]` (exit 1 if any check fails), `fg agents sync`, `fg run --combo X
  [--runs 3] [--from-step S]` (refuses unknown or doctor-unavailable combos), `fg run-step <run_dir> <step>`.

- [ ] **Step 1: Write failing tests:** `test_doctor_reports_each_check` (fake: all ok except opencode),
  `test_doctor_missing_env` (first check fails with a fix naming `.env`, later checks skipped),
  `test_cleanup_requires_confirmation`, `test_run_refuses_unavailable_combo`, `test_run_resumes_unfinished_first`.
- [ ] **Step 2:** `uv run pytest tests/test_omni_cli.py -q` → FAIL.
- [ ] **Step 3:** Implement; update README and runbook.
- [ ] **Step 4:** Pass; full suite green.
- [ ] **Step 5:** Commit `feat(stage2): fg doctor, agents sync, run and run-step`.

### Task 11: Live check

No new code unless it fails (then fix test-first in the owning task's files).

- [ ] **Step 1:** `uv run python -m fg doctor` → all checks ok except `opencode-deepseek` (unavailable).
- [ ] **Step 2:** `uv run python -m fg doctor --deep` → every available combo and role replies; cost a few cents.
- [ ] **Step 3:** `uv run python -m fg agents sync` twice → second run reports nothing changed.
- [ ] **Step 4:** Ask the user before a full paid run. With their yes: `uv run python -m fg run --combo
  pi-deepseek --runs 1` → `runs/pi-deepseek/<n>/card.json` exists; `meta.yaml` has outcome and costs; no `fg:`
  sessions left (`fg doctor --cleanup` lists none).
