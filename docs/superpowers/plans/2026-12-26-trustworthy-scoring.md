# Trustworthy Scoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve every finding in the spec (F1 to F19) on PR 7, so that a score or comparison can be trusted.

**Architecture:** Task 1 writes the spec's outcome rules as contract tests, with a strict `xfail` on each rule that is broken today. Tasks 2 to 10 each fix one part of the kit and remove their `xfail` marks. Task 11 remeasures and republishes, and Task 12 reviews the whole branch.

**Tech Stack:** Python 3.12, pytest, uv, Podman.

**Spec:** `docs/superpowers/specs/2026-12-26-trustworthy-scoring-design.md`

## Global Constraints

- Work on branch `trustworthy-scoring` (PR 7), in the existing checkout, because `runs/` exists only there. Never merge, tag or release. Do not push before Task 12.
- One task at a time. A task is done only when an independent reviewer subagent, who did not write it, approves it against the spec. Fix every finding that breaks a rule R1 to R8, then have it reviewed again.
- No paid model calls: no `fg run`, `fg doctor --deep` or `FG_LIVE=1`.
- Never delete or overwrite saved runs in `runs/`. Measure copies first. Back up what you replace.
- Do not commit the user's files: anything untracked or modified in `reports/` before this plan, or `HANDOVER.md`. Stage files by name.
- The repository is public. Commit no secrets, home folder paths or personal details.
- `TASK_VERSION` stays 2 and `IMAGE_SERIES` stays `"0.2.0"`. No Containerfile or `uv.lock` change, so all image tags stay the same.
- The model's task (`kit/task/`) does not change.
- Test first: see each new test fail for the expected reason before writing code.
- Run every command from the repository root. "All tests" means both of these, which can run at the same time:
  - `uv run --locked python -m pytest -q tests/test_eval_*.py tests/test_batches.py`
  - `uv run --locked python -m pytest -q tests kit/private/tests --ignore-glob='*test_eval_*' --ignore=tests/test_batches.py`
- Keep slow work short: split it into independent parts that run side by side, without skipping any test or overloading the computer.
- Commit messages end with a blank line and `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

- An app that starts, answers a few requests and then hangs: `below gate` at the build, zero for unanswered tests later (Tasks 1, 3).
- A change that deletes or empties the source folder: `scored` with static quality 0, never `incomplete` (Tasks 1, 2).
- A combination where every run fails, or every run has the same score: no division by zero and no false certainty (Task 8).
- A run measured partly before and partly after a scorer upgrade: refused or labelled, never silently mixed (Task 7).
- Ctrl-C during rescoring or replay: the next status and resume tell the truth (Tasks 7, 9).

## File Structure

| File | Responsibility in this plan |
|---|---|
| `tests/test_outcome_contract.py` (new) | The spec's rules as tests, one case per way a run can break |
| `fg/quality.py`, `fg/score.py` | Code that cannot be used scores zero for static quality |
| `fg/tagplugin.py`, `fg/runner.py`, `fg/scoring.py` | Test inventory, hangs, and turning measurements into outcomes |
| `fg/packages.py`, `fg/evidence.py` | Whose fault an installation failure is; replay and evidence bookkeeping |
| `fg/mutation.py` | When a mutation counts as caught |
| `kit/private/effectiveness/` | Linking a database fault to the test that met it |
| `fg/eval/steps.py`, `fg/eval/pipeline.py` | Images per measurement; complete rescoring |
| `fg/compare.py` | Delivery, Welch margins, consistent tables |

---

### Task 1: Outcome contract tests

Commit the spec and this plan with this task.

**Files:**
- Create: `tests/test_outcome_contract.py`

**Interfaces:**
- Consumes: the `run` fixture and `_evidence(run)` from `tests/test_scoring.py`; `stages()` from `tests/test_evidence.py`.
- Produces: `broken_today(finding: str)`, returning `pytest.mark.xfail(strict=True, reason=finding)`. Later tasks delete their own marks. Strict means a mark left behind fails the suite.

- [ ] **Step 1: Write the contract.** One parametrized test, `test_outcome(run, case, expected)`. Each case edits the good run. Build the inputs with the kit's real functions (`fg.quality.quality`, `fg.runner._summarise`), not by hand, so that a change in their output is noticed. Stub only `fg.quality._run`.

| Case id | Edit | Expected `status` | Also assert | Mark |
|---|---|---|---|---|
| `build_dead` | `tests.json` has `app_fault: true` | `below gate` | | |
| `build_hangs` | `tests.json` from `_summarise` over the real hidden suite collected with `FG_CRS=""`, every test unanswered, `timed_out: true` | `below gate` | total is 82 | F5 |
| `change_kills_app` for each of CR1 to CR5 | that footprint has `app_fault: true` | `scored` | total below the good run's | |
| `change_hangs_app` | CR3 footprint is `timed_out`, 10 tests answered, CR3 evidence row has `broken` | `scored` | `stages.CR3.change_correctness == 0` | F11 |
| `only_file_unparsable` | `quality-final.json` from a one-file project with a syntax error, CR5 `app_fault` | `scored` | final static quality is 0 | F2 |
| `one_file_unparsable` | the same with a second, valid file | `scored` | final static quality is 0 | F10 |
| `no_source_left` | `quality-final.json` from a folder with only `README.md`, CR5 `app_fault` | `scored` | final static quality is 0 | F2 |
| `scorer_failed` | CR3 footprint has `infrastructure: true` and a `startup_error` | `incomplete` | | |
| `cause_unclear` | CR3 footprint has a `startup_error` and neither flag | `incomplete` | | |
| `quality_tool_failed` | valid code, `quality-final.json` with `reasons` and `ruff_issues: null` | `incomplete` | | |
| `tests_do_not_load` | CR3 evidence row has `broken`, app works | `incomplete` | reason names CR3 | |

- [ ] **Step 2: Write the comparison contract.**

```python
@broken_today("F1")
def test_an_unreliable_combination_is_never_declared_better(run):
    good = _scored(run)  # one scored card
    a = [dict(good, combo="A", run=i, total=t, v1=t) for i, t in enumerate((94.0, 96.0))]
    a += [dict(good, combo="A", run=i, total=None, v1=None, status="below gate") for i in (3, 4, 5)]
    b = [dict(good, combo="B", run=i, total=t, v1=t) for i, t in enumerate((89.0, 90.0, 90.0, 90.0, 91.0))]
    row = next(l for l in comparison(a + b).splitlines() if l.startswith("| A vs B |"))
    assert "-52.0" in row and "inconclusive" in row

@broken_today("F8")
def test_every_table_agrees_that_a_run_is_scored(run):
    md = comparison([dict(_scored(run), v1=None)])
    assert "| 1/1 |" in md and "incomplete" not in md.split("## Individual attempts")[1]
```

- [ ] **Step 3: Run it.** `uv run --locked python -m pytest -q tests/test_outcome_contract.py`. Expected: only passes and `xfailed`; no `XPASS`, failure or error. Remove one mark at a time to confirm that each fails for the reason its finding gives, not from a mistake in the test.
- [ ] **Step 4: Run all tests, then commit** `Add contract tests for run outcomes`.

---

### Task 2: Code that cannot be used scores zero for static quality (F2, F10, F12)

**Files:**
- Modify: `fg/quality.py`, `fg/score.py` (`static_quality`), `fg/eval/steps.py` (`score_build`, `review_final`)
- Test: `tests/test_quality.py`, `tests/test_score.py`, `tests/test_eval_pipeline.py`, `tests/test_outcome_contract.py`

**Interfaces:**
- Produces: `quality()` results have `"unusable": str | None`. It is `"no Python source files"`, `"does not parse: <comma-separated files>"`, `"no functions"` or `None`, checked in that order.
- Produces: `steps._check_quality(q: dict | None, where: str) -> None`.

- [ ] **Step 1: Write failing tests.**

```python
# tests/test_quality.py; stub fg.quality._run so that no tool is needed
@pytest.mark.parametrize("files,why", [
    ({"README.md": "x"}, "no Python source files"),
    ({"a.py": GOOD, "b.py": "def g(:\n"}, "does not parse: b.py"),
    ({"a.py": "x = 1\n"}, "no functions"),
    ({"a.py": GOOD}, None)])
def test_unusable_code_is_named(tmp_path, monkeypatch, files, why): ...  # quality(tmp_path)["unusable"] == why

# tests/test_score.py
def test_unusable_code_scores_zero_and_is_complete():
    area = static_quality({**REF_QUALITY, "unusable": "does not parse: b.py", "ruff_issues": None}, W, LOC)
    assert area == {"score": 0.0, "complete": True, "reason": "does not parse: b.py"}

# tests/test_eval_pipeline.py: the scorer stub returns {"loc": 500, "ruff_issues": None, "reasons": {"ruff_issues": "no uvx"}}
def test_a_failed_quality_tool_stops_before_anything_else_is_paid_for(tmp_path): ...
    # raises ScorerUnavailable matching "no uvx"; no CR1 session was sent; after the stub recovers, run_pipeline finishes
def test_unusable_code_does_not_stop_the_run(tmp_path): ...  # "unusable" set and reasons non-empty: the run finishes
```

- [ ] **Step 2: Run them.** Expected: `KeyError: 'unusable'`, a non-zero score, and `DID NOT RAISE`.
- [ ] **Step 3: Implement.** In `_quality`, set `unusable` from `_parses` and `_functions`, and delete the `[syntax]` branch in `mypy()` with its test, which this replaces. `static_quality` returns `_area(0.0, True, reason)` first when `q.get("unusable")`; older files without the key behave as before. `_check_quality` raises `ScorerUnavailable` when `q` is `None`, or when `q["reasons"]` is non-empty and `unusable` is `None`. Call it for the build only when the build qualified, and always for the final code, before the paid review.
- [ ] **Step 4: Delete the F2 and F10 marks. Run all tests.** Expected: pass.
- [ ] **Step 5: Commit** `Score unusable code as zero and stop on failed quality tools`.

---

### Task 3: Apps that hang count against the model (F5, F11)

**Files:**
- Modify: `fg/tagplugin.py` (`pytest_collection_modifyitems`), `fg/scoring.py` (`_stages`, `_measure`)
- Test: `tests/test_runner.py`, `tests/test_scoring.py`, `tests/test_outcome_contract.py`

**Interfaces:**
- Produces: a stage in the scorecard has `"timed_out": True` when its hidden tests ran out of time.

- [ ] **Step 1: Write failing tests.**

```python
# tests/test_runner.py: a copy of tests/fixtures/tiny_app whose middleware blocks after the first request
def test_a_hanging_build_is_measured_on_active_tests_only(tmp_path):
    r = run_hidden_tests(hanging_app(tmp_path), [], timeout_s=8)  # the real hidden suite
    assert r["timed_out"] and r["ok"] and r["total"] == 82
    assert not [t for t in r["by_tag"] if t.startswith("cr:")]

def test_a_hanging_app_is_measured_on_the_changes_made_so_far(tmp_path):
    r = run_hidden_tests(hanging_app(tmp_path), ["CR1"], timeout_s=8)
    assert r["total"] == 91 and r["by_tag"]["cr:CR1"]["total"] == 9
```

- [ ] **Step 2: Run them.** Expected: total 127 instead of 82 and 91.
- [ ] **Step 3: Implement.** At collection, a test with a `skipif` marker whose first argument is `True` starts as `"skipped"` instead of `"collected"`. In `_stages`, copy `timed_out` from the result. In `_measure`, own tests that could not load are the model's result when that stage is `broken` or `timed_out`.
- [ ] **Step 4: Delete the F5 and F11 marks. Run all tests.** Expected: pass.
- [ ] **Step 5: Commit** `Count hanging apps against the model`.

---

### Task 4: Separate the app's installation from the scorer's tools (F4)

**Files:**
- Modify: `fg/packages.py`, `fg/evidence.py` (`_replay_one`)
- Test: `tests/test_packages.py`, `tests/test_evidence.py`

**Interfaces:**
- Produces: `package_args(app, image, connection=None, pins=None, tools: bool = True) -> list[str]`. `tools=False` prepares only the project's own requirements. The cache key for `tools=True` does not change; `tools=False` adds `b"project"` to the key.
- Produces: `RequirementsUnsatisfiable` is raised only when installing the project's own requirements fails. A failure that appears only with `pytest httpx` added raises `PackagesUnavailable`, with the text `conflict with the test tools the scorer adds` when the resolver says so (`unsatisfiable`). A network failure keeps its own message.

- [ ] **Step 1: Write failing tests** with the existing fake `subprocess.run` in `tests/test_packages.py`:

```python
def test_a_conflict_with_the_scorers_tools_is_not_the_apps_fault(app, monkeypatch): ...
    # stderr "FG_PROJECT_OK\nNo solution found": raises PackagesUnavailable, not RequirementsUnsatisfiable
def test_impossible_requirements_are_the_apps_fault(app, monkeypatch): ...
    # stderr "No solution found" without FG_PROJECT_OK: raises RequirementsUnsatisfiable
def test_the_replay_needs_only_the_projects_own_packages(app, monkeypatch): ...
    # tools=False: the install script does not contain "pytest httpx"
```

  In `tests/test_evidence.py`, assert that `replay` calls `package_args` with `tools=False` and that `measure` leaves the default. The stubs there take only positional arguments: let them accept `tools`.
- [ ] **Step 2: Run them.** Expected: the first raises the wrong class; the third fails with an unexpected keyword.
- [ ] **Step 3: Implement.** The install script writes `FG_PROJECT_OK` to stderr after the project's own installation succeeds, then installs with the tools if `tools` is true.
- [ ] **Step 4: Run all tests, then `uv run --locked python -m fg calibrate`.** Expected: all pass, 13 of 13 ok.
- [ ] **Step 5: Commit** `Blame the app only for its own requirements`.

---

### Task 5: Slow tests are not caught mutations (F3)

**Files:**
- Modify: `fg/mutation.py`
- Test: `tests/test_mutation.py`

**Interfaces:**
- Produces: `class TestsTimedOut(Exception)`, raised by `_pytest` instead of returning `["timed out"]`.
- Produces: `mutant_limit(baseline_s: float, timeout_s: float, mutants: int, workers: int) -> float`, equal to `max(30.0, 10 * baseline_s, timeout_s / max(1, mutants) * workers)`.
- Produces: `_caught(python: Path, copy: Path, limit_s: float, file: str, mutated: str, original: str) -> bool | None`. It writes the mutant and always restores the original.

- [ ] **Step 1: Write failing tests.**

```python
def test_the_limit_follows_the_projects_own_speed():
    assert mutant_limit(2, 900, 80, 4) == 45 and mutant_limit(20, 900, 80, 4) == 200 and mutant_limit(1, 60, 80, 4) == 30
def test_a_mutant_that_hangs_every_time_is_caught(tmp_path): ...       # the mutant loops, the original is quick: True
def test_a_test_run_that_is_slow_without_the_mutant_is_unmeasured(tmp_path): ...  # both exceed the limit: None
def test_one_slow_run_is_tried_again(monkeypatch, tmp_path): ...       # time-out, then []: False
def test_the_original_file_is_always_restored(tmp_path): ...           # after True, False, None and an exception
```

- [ ] **Step 2: Run them.** Expected: `ImportError` for `mutant_limit`; the slow run returns `True`.
- [ ] **Step 3: Implement.** Retry once after a crash or time-out. After two time-outs, run the original code under the same limit: caught if it passes in time, otherwise `None`. A crash and a time-out together give `None`. A time-out of the unmutated baseline keeps today's result, `the workspace's own tests fail before mutation`.
- [ ] **Step 4: Run all tests, then `fg calibrate`.** Expected: all pass.
- [ ] **Step 5: Commit** `Do not count slow test runs as caught mutations`.

---

### Task 6: Restart credit needs the test that met the fault (F7, F16)

**Files:**
- Modify: `kit/private/effectiveness/sitecustomize.py` (`note`), `kit/private/effectiveness/worker.py` (`run`, `storage_outcome`), `fg/calibrate.py` (`evidence_problem`)
- Test: `kit/private/tests/test_storage_faults.py`, `tests/test_calibrate.py`

**Interfaces:**
- Produces: each line in the database audit is JSON, `{"event": str, "test": str}`. `test` is `PYTEST_CURRENT_TEST` without its trailing ` (setup)`, ` (call)` or ` (teardown)`; a server process inherits it from the test that started it.
- Produces: `run()` results keep `"db": list[str]` and add `"db_tests": dict[str, list[str]]`, from event to test ids.
- Produces: `evidence_problem(result, expect, other="caught")` also reports outcomes that are not exactly the 16 names in `probes.FAULTS`.

- [ ] **Step 1: Write failing tests.**

```python
def test_an_unrelated_failure_earns_nothing(outcome): ...
    # one test restarts and never checks the data; another fails only in the second run: "unmeasured"
def test_the_test_that_met_the_loss_is_credited(outcome): ...            # RESTART_STORE: "caught"
def test_a_restarted_server_process_is_credited_to_its_test(outcome): ... # the server is started with subprocess: "caught"
def test_an_empty_or_partial_result_fails_calibration():
    assert evidence_problem({"outcomes": {}}, {}) and evidence_problem({"outcomes": {"capacity": "caught"}}, {})
```

- [ ] **Step 2: Run them.** Expected: `caught` for the unrelated failure; `None` for the empty result.
- [ ] **Step 3: Implement** in `storage_outcome`: `caught` if a test that met the fault newly fails in its call; `unmeasured` if only other tests newly fail in their call; otherwise `survived`. Keep the rule that more than half of the tests failing is `unmeasured`.
- [ ] **Step 4: Run all tests, then `fg calibrate`.** Expected: all pass; `storage_restart` and `process_restart` stay ok.
- [ ] **Step 5: Commit** `Credit restart checks only to the test that met the fault`.

---

### Task 7: Image identity for every measurement, and complete rescoring (F6, F15, F17)

**Files:**
- Modify: `fg/eval/steps.py`, `fg/eval/pipeline.py` (`_reset`), `fg/scoring.py` (`_images`), `fg/compare.py`
- Test: `tests/test_eval_pipeline.py`, `tests/test_evidence.py`, `tests/test_scoring.py`

**Interfaces:**
- Produces: `meta.yaml` `scorer_images` has the keys `score-build`, `CR1` to `CR5` and `review-final`.
- Produces: `card["images"]: dict[str, str]` with those keys plus `evidence` and `acceptance`. The expanded profile leaves out `CR1` to `CR5`, since the replay replaces them.
- Produces: `card["unrecorded_images"]: list[str]`, the expected keys without a value.
- A `below gate` card has `images["score-build"]` too, and the comparison checks it: its zero counts in delivery (R4, R6). `invalid` and `incomplete` runs are not checked.
- `run_step(ctx, "score")` refuses while an earlier step is unfinished, naming `fg run` as the way on. Otherwise a rescored build that now qualifies would be marked done without its change requests (R8).
- Produces: `steps.measure_final_quality(ctx) -> None`, used by `review_final` and by `score_build` on a run whose `review-final` is done.

- [ ] **Step 1: Write failing tests.**

```python
def test_swapped_images_are_different(run): ...            # {"score-build": "a", "CR1": "b"} against the reverse: comparison raises
def test_acceptance_and_evidence_must_share_an_image(run): ...  # score(run, replay=True) is incomplete, reason "different images"
def test_unrecorded_images_are_named_in_the_report(run): ...    # section "## Not verified" lists the run and "score-build"
def test_the_final_quality_image_is_recorded(tmp_path): ...     # after run_pipeline, scorer_images has "review-final"
def test_rescoring_the_build_remeasures_all_static_quality_and_leaves_score_to_do(tmp_path): ...
    # finished run, run_step "score-build": quality ran on both trees, no session was sent, "score" is not done;
    # run_pipeline then ends with done=True, and still no session was sent
def test_rescoring_that_now_qualifies_runs_the_skipped_steps(tmp_path): ...  # steps marked "skipped" run on resume
```

- [ ] **Step 2: Run them and see each fail.**
- [ ] **Step 3: Implement.** Resetting `score-build` also forgets the `score` step and every step marked `skipped`. The comparison checks each key on its own and names the runs, the images and the free command that measures them again. For `score-build` and `review-final`: `fg run-step RUN score-build --force`, then `fg run-step RUN score`. For `evidence`: `fg evidence RUN`. For `acceptance`: `fg evidence RUN --acceptance`. For `CR1` to `CR5`: `fg evidence RUN --acceptance`, then compare with `--expanded`; never `run-step RUN CR1`, which pays for new sessions.
- [ ] **Step 4: Run all tests.** Expected: pass.
- [ ] **Step 5: Commit** `Record and compare the image behind every measurement`.

---

### Task 8: Compare what was delivered, with honest margins (F1, F8, F9, F18)

**Files:**
- Modify: `fg/compare.py`
- Test: `tests/test_scoring.py`, `tests/test_outcome_contract.py`

**Interfaces:**
- Produces: `delivered(card: dict) -> float | None`: the total if scored, `0.0` if below gate, otherwise `None`.
- Produces: `welch(a: list[float], b: list[float]) -> float | None`: the 95% margin of the difference in means with Welch-Satterthwaite degrees of freedom, using the largest `T95` key not above them. `None` if a list has fewer than 2 values or both variances are 0. Rounding can put the degrees of freedom just below 1 (`[90, 90]` against `[80, 81]`): treat that as 1.
- Produces: `verdict(a, b) -> tuple[float, float | None, str]`; the word is `"different"` or `"inconclusive"`. `noise()` is removed.

- [ ] **Step 1: Write failing tests.**

```python
MEDIUM, HIGH = [89.0, 87.7, 84.2, 84.4, 86.6], [88.3, 89.2, 87.3, 88.1, 87.3]
def test_margins_come_from_the_two_combinations_compared():
    gap, margin, word = verdict(HIGH, MEDIUM)
    assert (round(gap, 2), round(margin, 2), word) == (1.66, 2.56, "inconclusive")
def test_a_clear_gap_is_different(): assert verdict([90, 91, 90, 91, 90], [80, 81, 80, 81, 80])[2] == "different"
@pytest.mark.parametrize("a,b", [([0, 0, 0], [0, 0, 0]), ([90, 90], [80, 80]), ([90], [80, 81])])
def test_no_certainty_without_spread_or_repeats(a, b): assert verdict(a, b)[1:] == (None, "inconclusive")
def test_other_combinations_do_not_change_a_verdict(run): ...  # the A vs B row is identical with and without combo C
def test_invalid_and_incomplete_runs_have_their_own_columns(run): ...
```

- [ ] **Step 2: Run them and see each fail.** Update older tests that expect `tie`, the pooled `2.0` margin or the old summary columns; list each changed expectation in the commit message.
- [ ] **Step 3: Implement** this report order:
  1. `| Combination | Attempts | Scored | Below gate | Invalid | Incomplete | Delivery | ± | Lowest | Highest | Score when successful |`. `Scored` reads `n/attempts`. Delivery, ±, lowest and highest use `delivered()`; ± is the combination's own 95% margin.
  2. `| Pair | Gap | Margin | Verdict |` on delivery. The text above it says that `inconclusive` does not mean equal, that margins do not adjust for many pairs, and that invalid and incomplete runs are left out.
  3. `## Against the original formula`: `| Combination | Paired | Original | Score | Change |`, only over runs with both scores.
  4. The existing sections (test effectiveness, sensitivity, runs left out, not verified, mean area scores, individual attempts), all with `total is not None` as the one definition of scored.
- [ ] **Step 4: Delete the F1 and F8 marks. Run all tests.** Expected: pass, and no `xfail` is left in `tests/test_outcome_contract.py`.
- [ ] **Step 5: Commit** `Compare delivery with per-pair margins`.

---

### Task 9: Truthful batch status (F13, F14)

**Files:**
- Modify: `fg/evidence.py` (`batch`, `replay`), `fg/batches.py` (`unscored`)
- Test: `tests/test_evidence.py`, `tests/test_batches.py`

**Interfaces:**
- Produces: `acceptance-replay/PENDING` exists from the start of a replay until all five stages are saved.
- Produces: `batches.unscored` also returns finished valid runs that have this marker.

- [ ] **Step 1: Write failing tests.**

```python
def test_a_rejected_run_is_not_measured(tmp_path, monkeypatch): ...      # review.yaml "invalid: x"; its probe would raise; batch() == 0
def test_a_batch_of_only_rejected_runs_has_nothing_to_measure(tmp_path): ...  # returns 0
def test_an_interrupted_replay_needs_scoring(tmp_path, monkeypatch): ...  # KeyboardInterrupt at CR3: in unscored(); after a full replay, not
def test_a_saved_replay_is_not_marked(tmp_path): ...                      # all five cached: no marker is left
```

- [ ] **Step 2: Run them and see each fail.**
- [ ] **Step 3: Implement.** `test_a_scorer_fault_is_never_saved_as_a_replay` expects no replay folder at all: change it to expect no stage result, and the marker. Use `fg.validity.rejected` to skip runs. `--resume` already repeats both evidence commands; check that with the script test in `tests/test_batches.py`.
- [ ] **Step 4: Run all tests, then commit** `Show unfinished replays and skip rejected runs`.

---

### Task 10: Strict input in the reference app (F19)

**Files:**
- Modify: `kit/private/reference/refapp/timeutil.py`, `kit/private/reference/refapp/recurrence.py`, `kit/private/reference/refapp/service.py`
- Test: `tests/test_private_kit.py`

- [ ] **Step 1: Read `kit/task/contract.md` and the change request that adds monthly repeats** for the exact formats and error codes. It gives dates as `YYYY-MM-DD`, starts as `YYYY-MM-DDTHH:MM` and `week` as `1`, `2`, `3`, `4` or `-1`. JSON does not separate `2.0` from `2`, so the contract leaves that one open; the user asked for the strict reading (F19). The hidden tests must not start to require it.
- [ ] **Step 2: Write failing tests** that send each input to the reference app and expect the contract's error: start `2027-2-1T9:00` (`invalid_request`), `until` `20270201` and `2027-W05-1`, `week: 2.0`, `week: true` (`invalid_repeat`; `true` is already rejected), and the same week date as `from` of a schedule (`invalid_request`).
- [ ] **Step 3: Implement**, comparing the parsed value's canonical text with the input and requiring `type(week) is int`.
- [ ] **Step 4: Run all tests and `uv run --locked python -m fg validate`.** Expected: the reference passes every stage and every mutant is caught, as before. Do not change the hidden tests.
- [ ] **Step 5: Commit** `Make the reference app strict about dates and week numbers`.

---

### Task 11: Remeasure, republish and document

**Files:**
- Modify: `CHANGELOG.md` (Unreleased), `docs/scoring.md`, `docs/runbook.md`, `reports/scoring-historical.md`, `reports/scoring-measured.md`, `reports/scoring-expanded.md`, `reports/claude-code-vs-pi-5runs.html`
- Local only, never committed: `HANDOVER.md`, `runs/`

- [ ] **Step 1: Copy the 46 saved runs** without `sessions/`, `work/` and `transcript.json` to a scratch folder outside the repository. On the copies run `fg evidence COPY --jobs 4` (about 12 minutes), `fg evidence COPY --acceptance --jobs 4`, and mutation testing of each frozen build four at a time (about 11 minutes). Run them in the background, one after another.
- [ ] **Step 2: Compare** status, total and every fault outcome with the saved runs. Explain each difference by a finding ID. An unexplained difference is a bug: stop and fix it.
- [ ] **Step 3: Break copies of `claude-mistral-5-flash/6`** (87.9 when intact) and score them in the real containers: crash at CR3, syntax error in the only source file at CR5, hang at the build, hang at CR3, impossible requirement at CR3. Expected: each is `scored` below 87.9 or `below gate`, never `incomplete`.
- [ ] **Step 4: Back up, then install the new measurements** in `runs/`. Copy the replaced files to `runs/.set-aside-2026-12-26-before-test-attribution/` first.
- [ ] **Step 5: Regenerate the three published tables** with `fg compare reproduction/scoring` (`--historical`, none, `--expanded`). Individual scores must not change; only the report's layout and verdicts may.
- [ ] **Step 6: Correct the HTML report.** Say `inconclusive` instead of `tie`. The statement that DeepSeek scored higher at high reasoning becomes: +1.7 with a margin of ±2.6, inconclusive. Recompute every margin in it with `fg.compare.welch`.
- [ ] **Step 7: Update the docs and changelog** for every changed rule, breaking changes first. Remove claims that no longer hold.
- [ ] **Step 8: Run all tests and `fg calibrate`, then commit** `Remeasure saved runs and correct the published comparisons`.

---

### Task 12: Review of the whole branch

- [ ] **Step 1: Two independent reviewer subagents**, neither of whom implemented a task, review `git diff origin/main...HEAD` against the spec. One tries to make a broken or unreliable run look better than it is (R1 to R3). The other checks statistics, image identity, reports and status (R4 to R8). Each must reproduce what it reports and name the rule it breaks.
- [ ] **Step 2: Fix each confirmed finding** test-first, add a case to `tests/test_outcome_contract.py` when it is about an outcome, and have the same reviewer check it. Repeat until neither reviewer has a finding that breaks a rule.
- [ ] **Step 3: Final evidence:** all tests, `fg calibrate`, no `xfail` in the contract, unchanged image tags, and no private file in the diff.
- [ ] **Step 4: Report to the user:** each finding with its commit and review result, any score that changed and why, and what is untested. Ask whether to push to PR 7.
- [ ] **Step 5: After their yes, push the branch and update PR 7's description** with the finding table and what was not tested. Then ask separately whether to merge.
