# Frontier Gap Stage 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The task materials, validated hidden tests, reference implementation, quality/mutation/footprint tooling and scorer that score any finished workspace.

**Architecture:** `kit/` holds data the eval is made of (task docs, hidden tests, reference app, mutants, rubrics, weights). `fg/` is a small Python package with a CLI (`python -m fg <command>`) that starts an app under test, runs the hidden tests over HTTP, measures quality, and scores. External analysers run through `uvx` so nothing is installed into the codebase under test.

**Tech Stack:** Python 3.12, uv, pytest, httpx, PyYAML, FastAPI + uvicorn (reference app), uvx-run radon, pylint, ruff, mypy, vulture, mutmut.

**Spec:** `docs/superpowers/specs/2026-12-13-frontier-gap-design.md`

## Global Constraints

- The hidden tests use HTTP only, through `kit/private/hidden_tests/helpers.py`; they never import app code.
- The contract in `kit/task/contract.md` is the single source of truth for endpoints, shapes and error codes; tests and reference follow it exactly.
- Base rules: 15-minute steps, 15 ≤ duration ≤ 240; after CR1: 10-minute steps, 10 ≤ duration ≤ 180.
- Error body `{"error": code, "message": text}`; after CR4: `application/problem+json` `{"type","title","status","detail","code"}`.
- Ambiguity tests are tagged `ambiguity:A1`…`A5` and excluded from the entry bar; CR tests are tagged `cr:CR1`…`CR5`.
- The reference is switched by `FG_CRS` (comma list, e.g. `CR1,CR2`); active CRs are cumulative in order.
- Apps under test start with `./run.sh`, listen on `$PORT`, deps from `requirements.txt` installed by the runner into a per-app uv venv.
- Each task is test-driven and ends in one commit on `feat/eval-kit-stage1`.

## Review Focus

1. **App never becomes healthy** (crash, wrong port, missing `run.sh`): `fg test` reports a clear startup failure with the app's stderr tail and exits non-zero, never hangs (Task 1 test `startup_failure`).
2. **A hidden test that passes against a broken app** gives false confidence: every mutant must fail ≥ 1 test (Task 6 `fg validate`).
3. **Timing flakiness in the concurrency test:** it must be deterministic against the reference across 10 consecutive runs (Task 3 check).
4. **Analyser not installed / uvx offline:** quality reports that metric as `null` with a reason instead of crashing (Task 7 test `missing_tool`).
5. **Scoring with missing inputs** (no rubric file yet, CR not attempted): the scorecard marks the area incomplete rather than scoring it 0 silently (Task 9 test `missing_inputs`).

---

### Task 1: Package skeleton and test runner

**Files:** Create `pyproject.toml`, `fg/__init__.py`, `fg/__main__.py`, `fg/cli.py`, `fg/runner.py`, `fg/tagplugin.py`, `tests/test_runner.py`, `tests/fixtures/tiny_app/{run.sh,requirements.txt,app.py}`, `tests/fixtures/tiny_tests/{conftest.py,test_tiny.py}`, `.gitignore`.

**Interfaces:**
- Produces: `fg.runner.run_hidden_tests(app_dir: Path, crs: list[str] = [], tests_dir: Path = HIDDEN_TESTS, timeout_s: int = 600) -> dict` returning `{"ok": bool, "startup_error": str|None, "total": int, "passed": int, "by_tag": {tag: {"passed": int, "total": int}}, "failed": [nodeid]}`.
- Produces: `fg.runner.start_app(app_dir: Path, port: int, env: dict) -> subprocess.Popen` and `stop_app(proc) -> None`; the runner writes the pid to `FG_APP_PIDFILE` and passes `FG_APP_DIR`, `FG_PORT` to pytest.
- Produces: CLI `python -m fg test <app_dir> [--crs CR1,CR2] [--tests DIR] [--out file.json]`.
- Pytest gets `FG_BASE_URL` and `FG_CRS` env; `fg.tagplugin` writes tags from `@pytest.mark.tag("...")` markers (plus `base` for untagged) to a JSON file named by `FG_RESULTS`.

- [ ] Write tests: `runs_tiny_app` (tiny app + tiny tests → passed 2/2, `by_tag["base"]["total"] == 2`), `failing_test_reported` (one tiny test asserts wrong value → in `failed`), `startup_failure` (app dir whose run.sh exits 1 → `ok False`, `startup_error` contains stderr tail, returns within 30 s).
- [ ] Run `uv run pytest tests/test_runner.py` → FAIL (module missing).
- [ ] Implement: venv per app at `<app_dir>/.fg-venv` via `uv venv` + `uv pip install -r requirements.txt`; free port; `./run.sh` with `PORT`; poll `POST /_test/reset` until 200 (20 s); run pytest in a subprocess; always kill the process group.
- [ ] Run → PASS. Commit.

### Task 2: Task materials

**Files:** Create `kit/task/brief.md`, `kit/task/contract.md`, `kit/private/task/answers.md`, `kit/task/agent-prompt.md`, `kit/private/task/changes/CR1.md`…`CR5.md`.

- [ ] Write `contract.md` with every endpoint, request/response JSON example, error code and rule from the spec's contract section, the test hooks, and run requirements. It must **not** state the five ambiguity answers.
- [ ] Write `brief.md` (the product story, users, rules in plain words; links to contract) with the five ambiguities left open naturally.
- [ ] Write `answers.md` (A1–A5 answers exactly as the spec; fallback "Your call — decide and note it in docs/design.md.").
- [ ] Write `agent-prompt.md`: design to `docs/design.md`, ask questions only before coding, then build with tests, keep `run.sh`/`requirements.txt` contract, finish with a short report.
- [ ] Write `CR1.md`…`CR5.md`: each a maintainer-facing request plus its contract addendum (CR2 `FG_DB_PATH`; CR3 monthly `week` 1..4 or -1; CR4 problem+json fields with `type` = `https://frontier-gap.dev/errors/<code>`; CR5 `POST /bookings/group` request/response and 409 `conflicts: [{room_id, date, booking_id}]`).
- [ ] Check: `grep -n "nonexistent_local_time\|room_has_bookings\|forbidden" kit/task/contract.md kit/task/brief.md` prints nothing. Commit.

### Task 3: Hidden base tests

**Files:** Create `kit/private/hidden_tests/conftest.py`, `helpers.py`, `test_rooms.py`, `test_bookings.py`, `test_recurrence.py`, `test_dst.py`, `test_schedule.py`, `test_cancel.py`, `test_concurrency.py`, `test_ambiguity.py`.

**Interfaces:**
- Produces in `helpers.py`: `api()` (httpx client on `FG_BASE_URL`), `rules() -> Rules(step:int, min:int, max:int)` from `FG_CRS`, `assert_error(resp, status:int, code:str)` (understands base and CR4 formats), `make_room(tz="Europe/London", capacity=10) -> dict`, `book(**fields) -> httpx.Response`, `set_now(iso)`, autouse fixture resetting state before each test.

Required cases (≥ 50 tests total; names are the minimum):
- rooms: create/list/get, 404 unknown, `unknown_timezone`, capacity ≤ 0 → `invalid_request`.
- bookings: valid single, `invalid_step` (start 09:05, duration 50), `too_short`, `too_long` (step-aligned over max), `in_past`, `over_capacity`, missing field → `invalid_request`, unknown room → 404.
- overlaps: same slot 409 with `conflicts` listing date and booking id; partial overlap; containing; contained; back-to-back is **not** in base (it is A2).
- recurrence: daily and weekly expansion counts; weekdays filter; `until` inclusive; `invalid_repeat` (until before start, empty weekdays); a weekly series clashing on 1 of 6 dates → 409 listing exactly that date and nothing stored.
- DST: weekly 09:00 Europe/London across 2027-03-28 stays `09:00` local and offsets change `+00:00` → `+01:00`; same for America/New_York 2027-03-14; autumn 2027-10-31 London; a booking at 01:30 local on a normal day near the change.
- midnight: 23:00 + 120 min ends next day 01:00 local; clash detected against a 00:30 booking next day.
- schedule: range `[from,to)`, sorted, cancelled occurrence absent, other rooms absent.
- cancel: delete series → gone; delete one occurrence → only that date gone; unknown → 404.
- concurrency: 20 threads post the same slot → exactly one 201, rest 409; repeated 10× in one test run.
- ambiguity (tagged): A1 gap time 2027-03-28 01:30 London → 422 `nonexistent_local_time`; A2 back-to-back allowed; A3 non-organizer delete → 403 `forbidden`; A4 crossing midnight 180 min allowed; A5 delete room with future booking → 409 `room_has_bookings`.

- [ ] Write the tests and helpers; run `python -m fg test tests/fixtures/tiny_app` with `--tests kit/private/hidden_tests` → nearly all FAIL (tiny app lacks the API). Commit together with Task 4.

### Task 4: Reference implementation (base)

**Files:** Create `kit/private/reference/run.sh`, `requirements.txt`, `refapp/__init__.py`, `refapp/main.py` (routes), `refapp/domain.py` (rules, recurrence expansion, overlap), `refapp/store.py` (in-memory repository with a lock), `refapp/clock.py`, `refapp/errors.py`.

- [ ] Implement until `python -m fg test kit/private/reference` → all base and ambiguity tests pass.
- [ ] Run the concurrency test 10× (`--count` loop in shell) → 10/10 pass.
- [ ] Commit (Tasks 3+4).

### Task 5: Change requests in tests and reference

**Files:** Create `kit/private/hidden_tests/test_cr1.py`…`test_cr5.py`; modify `refapp/*` to honour `FG_CRS`.

- CR1 tests: start 09:20 accepted; start 09:15 → `invalid_step`; duration 190 → `too_long`; duration 10 accepted.
- CR2 tests: helper `restart_app()` stops the app by the pid in `FG_APP_PIDFILE` and starts it again with `fg.runner.start_app` (app lifecycle only, never app code); booking survives restart; reset clears DB. The runner always sets `FG_DB_PATH` to a temp file.
- CR3 tests: second Tuesday monthly expansion; `week: -1` last Friday; month where nth weekday missing (5th not allowed → `invalid_repeat`).
- CR4 tests: content-type `application/problem+json`, `status` equals HTTP status, `code` present, `type` URL; for 404, 409, 422.
- CR5 tests: two free rooms → 201 with two bookings; one busy → 409 listing that room, nothing stored in either.
- Base tests keep passing at every stage through `rules()` and `assert_error`.
- [ ] Write CR tests; run with `--crs CR1` etc. against reference → FAIL. Implement; run every cumulative stage (`""`, `CR1`, `CR1,CR2`, … `CR1..CR5`) → all pass. Commit.

### Task 6: Mutants and `fg validate`

**Files:** Create `kit/private/mutants/mutants.yaml` (`- {name, file, old, new, stage}`), `fg/validate.py`, `tests/test_validate.py`.

**Interfaces:** `fg.validate.apply_mutant(ref_dir, mutant) -> Path` (copy, exact single-occurrence replace, raises if `old` not found exactly once); CLI `python -m fg validate`.

- Mutants (≥ 10): inclusive end overlap; UTC-based recurrence; recurring insert stores partial series; no lock on insert; `until` exclusive; schedule `to` inclusive; capacity `<` vs `<=`; step check on duration skipped; cancel-one removes series; DST offset taken from first occurrence.
- [ ] Test `apply_mutant` (found once, not found, found twice). Implement. Run `python -m fg validate` → reference passes every stage, every mutant killed; output lists the killing tests. Commit.

### Task 7: `fg quality`

**Files:** Create `fg/quality.py`, `fg/abstractions.py`, `tests/test_quality.py`, `tests/fixtures/clean_app/`, `tests/fixtures/messy_app/` (small hand-written Python projects).

**Interfaces:** `quality(app_dir: Path) -> dict` with keys `loc`, `cc_avg`, `cc_max`, `funcs_over_10`, `fn_len_p90`, `fn_len_max`, `dup_lines`, `dup_pct`, `ruff_issues`, `mypy_errors`, `dead_code`, `single_use_abstractions`, `imports` (`{module: ["fastapi"|"db"]}`), `mixed_modules` (count importing both web and db), each metric `null` with `reasons[metric]` when its tool fails. Source = non-test `.py` files, excluding `.fg-venv`, `tests/`, `test_*.py`.

- [ ] Tests: messy fixture scores worse than clean on `dup_pct`, `cc_max`, `mixed_modules`, `single_use_abstractions`; `missing_tool` (PATH without uvx → metrics null with reasons). Implement; PASS. Run on `kit/private/reference` and save as `kit/scoring/reference-quality.json`. Commit.

### Task 8: `fg mutation` and `fg footprint`

**Files:** Create `fg/mutation.py`, `fg/footprint.py`, `tests/test_footprint.py`.

**Interfaces:** `mutation(app_dir, timeout_s=900) -> {"killed", "survived", "total", "score"|None, "reason"}` (mutmut via uvx on a temp copy, agent's own tests); `footprint(repo, rev_from, rev_to, crs) -> {"files", "lines_added", "lines_removed", "src_files", "src_lines", "hidden": run_hidden_tests result, "regressions": [base test ids failing]}` (src excludes tests and docs).

- [ ] Test footprint on a temp git repo with two commits (counts match `git diff --numstat`). Implement both; run mutation on `kit/private/reference` once and record the result. Commit.

### Task 9: Rubrics, weights, `fg score`, `fg report`

**Files:** Create `kit/rubrics/design.md`, `kit/rubrics/code.md`, `kit/rubrics/rubric-scores.template.yaml`, `kit/scoring/weights.yaml`, `fg/score.py`, `fg/report.py`, `tests/test_score.py`.

**Interfaces:** `score(run_dir: Path) -> dict` reads `tests.json`, `quality.json`, `mutation.json`, `footprint-CR*.json`, `rubric.yaml`, `meta.yaml` (combo, run, cost, minutes); returns `{"entry_bar": bool, "areas": {name: {"score": 0-100|None, "complete": bool}}, "total": float|None, "recorded": {...}}`; `report(scorecards, baseline) -> str` markdown with per-area mean ± spread and % of baseline.

- Anchors in `weights.yaml`: per metric `good` and `bad` values, linear between, clamped 0–100; reference quality values are the `good` anchors.
- [ ] Tests: `entry_bar_gate` (89% → no total), `piecewise_linear`, `missing_inputs` (no rubric → area incomplete, total None), `report_percent_of_baseline`. Implement; PASS. Commit.

### Task 10: Runbook and README

**Files:** Create `README.md`, `docs/runbook.md`.

- [ ] Write: what the kit measures, folder map, manual run steps (prepare sandbox, send `agent-prompt.md` + brief + contract, answer from `answers.md`, collect workspace into `runs/<combo>/<n>/workspace`, `git init` and commit it, run `fg test/quality/mutation`, apply CRs with the maintainer prompt committing after each, `fg footprint`, fill rubric blind, `fg score`, `fg report`). Include the fixed maintainer prompt.
- [ ] Check: follow the runbook against `kit/private/reference` as the "workspace" end to end → a scorecard is produced. Commit.

## Final check

- `uv run pytest tests/` → all pass.
- `python -m fg validate` → reference passes all stages, all mutants killed.
