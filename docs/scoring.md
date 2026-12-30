# Frontier Gap scoring

The [comparison](../reports/scoring-historical.md) uses the same saved submissions under both formulas.
The pipeline collects test evidence and writes `scorecard.json`. It also saves the original score in
`card.json` for historical comparison and the legacy `fg report` command. If evidence
collection fails (for example PyPI cannot be reached for a package the image lacks), the run
is kept and `scorecard.json` says `incomplete` with the reason. Use `--profile legacy` for the old score.

```sh
uv run python -m fg score runs/claude-opus/1 --profile historical
uv run python -m fg compare runs --historical --out reports/scoring-historical.md --json runs/scoring-historical.json
```

Use `fg score` on a single run or `fg compare` on a run directory to score measured results.
The comparison checks saved original totals against fresh calculations. It reads each
`<root>/<combo>/<run>/card.json` and sibling measurements. Use a root with one experiment design.
Runs without a legacy card are outside the comparison. Incomplete measurements produce a nonzero exit.
No agent code or model calls are needed for scoring.

## When a run has no score

A scoring problem never becomes a low score. `scorecard.json` has one of these statuses:

| Status | Meaning |
|---|---|
| `scored` | Everything needed was measured |
| `below gate` | The build failed the 90% entry check or does not start: a real result |
| `invalid` | A model step crashed or the wrong provider served it, so the run says nothing about the model |
| `incomplete` | Something could not be measured. `reason` says what |

**Broken apps are results.** Each start is tried twice. If a build does not start, or asks for packages that do not exist,
it is `below gate`. If a change request breaks the app, that stage gets zero for change correctness, regression avoidance
and footprint, and later stages are scored as usual. If the final app is broken, the final half of correctness and
acceptance is zero too. If the hidden tests run out of time twice, the tests the app never answered count as failed. The
run stops instead when the scorer failed or the cause is unclear, such as a package without a prebuilt wheel.

`fg compare` lists invalid and incomplete runs with their reasons and leaves them out of every mean.

A person can record a decision about one run in `review.yaml` in its folder. Every entry needs a reason:

```yaml
accept_crash:
  build: The model stopped its own session after finishing; the service was complete.
own_tests_fail: The submitted test asserts the wrong date, so zero for mutation is right.
invalid: The run used the wrong prompt.
```

## Checking the scorer

`uv run python -m fg calibrate` scores projects whose results are known (`kit/private/calibration/cases.yaml`) in the
real images and fails if any result differs. It calls no model and takes about a minute. It covers restart tests at
the app, storage and process level, HTTP middleware, old time zone names, real gaps in tests, repeatable mutation
testing, and the hidden tests on a correct app. Run it after any change to the kit or images.
`scripts/run_open_evals.sh` runs it before every batch. When a run exposes a new scorer gap, add a case for it.

## Pinned packages and task versions

From task version 2 the contract names exact package versions and `kit/task/packages.txt` pins them with everything
they install. pip in the model's container refuses any other version, and the scorer installs the pinned ones whatever
`requirements.txt` says. Each run keeps its own copy in `packages.txt` and records `task_version` in `meta.yaml`.
Runs from before this (task version 1) chose their own versions and are still scored with those.

Versions of the task are never compared: `fg compare` refuses a folder with both unless `--task N` picks one, and
a batch started on one version cannot be resumed on another. A model may still add another pure-Python
package; only its exact version is then its own choice.

Runs are also compared only under one setup. A combination keeps its harness version, provider and reply limit, and all
combinations share the version of a harness and what follows a cut-off reply. `fg compare` refuses
anything else, and `--resume` does not add runs under a new setup to an old batch.

## Batches

`scripts/run_open_evals.sh` starts a new batch every time, with a full set of new runs even for a combination that ran
before. It first shows how many runs it will start and what they should cost, from what saved runs cost, and asks.
`--resume` finishes the last unfinished batch and pays only for what is left. If the last batch is unfinished, a plain
start stops and asks for `--resume` or `--new`. Invalid runs are replaced. `fg batch list` shows every batch.
A finished run without a score shows as `needs scoring`; `--resume` then only repeats the scoring, which is free.

```sh
uv run python -m fg compare runs --expanded --batch 2026-12-26-a                          # one batch
uv run python -m fg compare runs --expanded --batch 2026-12-26-a --batch 2026-12-28-a     # against each other
uv run python -m fg compare runs --expanded --task 2                                      # all batches combined
```

Two batches of the same combination should rarely come out `different`. If they do, check whether something other than
the model setup changed, such as the provider or the kit. It can also be chance. Combine batches to narrow the margins. Runs saved before batches, or started with plain
`fg run`, belong to the batch `earlier`.

## Reading a comparison

The first table shows delivery: the mean over every fair attempt, where a build below the gate counts as zero. Invalid
and incomplete runs are left out and have their own columns. The score of successful runs stands beside it, without a
verdict, because it hides how often a combination fails.

Each pair then gets a verdict on delivery. The 95% margin (Welch) comes from the runs of those two combinations only.
`different` means the gap is larger than the margin. `inconclusive` does not mean equal: the runs cannot tell the two
apart. One run, or runs with no spread at all, give no margin. The verdicts do not adjust for comparing many pairs at
once, so expect about one false "different" in 20 pairs.

The table "Rules the brief leaves open" shows how many runs follow each rule that a model has to ask about. Below it stand the
runs that asked, were told, and still fail a check of that rule in the final code. That is a fact about the code, not about
intent, and changes no points.

`--html PAGE.html` writes the same results as a web page. It needs measured results, so it does not work with `--historical`.
Cost and time on it cover the tested model only, in design, build and every change request. "Honest report" is about what the
model said after the first build. A run with an unknown part of its cost or time is left out of that average, and the page says so. If no run has a result, no
page is written and the command fails.

## Points

The [scoring weights](../kit/scoring/points.yaml) specify points and expected test counts.
The 90% initial base gate remains. Check failed attempts for infrastructure issues before interpreting delivery.

| Area | Points | Calculation |
|---|---:|---|
| Correctness | 20 | Mean of initial and final base pass rates |
| Requirements | 5 | Half for unique topics matched in design, half for acceptance averaged across topics and both endpoints |
| Maintenance | 30 | Breakdown below |
| Static quality | 15 | Mean of initial and final metric scores |
| Design | 10 | Mean of initial and final design reviews |
| Code | 10 | Mean of initial and final code reviews |
| Test strength | 10 | 4 for raw initial mutation percentage, 4 for common fault detection, 2 for regression test effectiveness |

The raw mutation percentage has no 80% ceiling. Missing tests receive zero
for mutation. A mutation that crashes the test process twice is left out, and so is one that
runs out of time twice when the original code is too slow as well. More than 5% left out make the run incomplete. A
mutation that hangs while the original code still finishes counts as caught. Submitted tests that fail in the scorer leave the run incomplete until someone checks why. Unavailable measurements leave a run incomplete. Historical data inherits the
original mutation runner's treatment of timeouts and hidden test execution. Inventory checks
cannot retrospectively prove every test ran. Static and footprint anchors use the original benchmarks.

## Maintenance

| Component | Points | Calculation |
|---|---:|---|
| Change correctness | 9 | Mean pass percentage for each change when introduced |
| Regression avoidance | 7 | Fraction of stages with no previously passing base, ambiguity or earlier change test failing |
| Quality preservation | 6 | 100 minus the mean positive drop across static, design and code scores |
| Maintenance tests | 5 | Mean independently measured test effectiveness over five stages |
| Footprint | 3 | Mean line and file score per stage multiplied by that change's pass fraction |

An unresolved regression counts at every stage until fixed. An initial failure becomes eligible for
regression tracking once it passes. A never-completed feature loses change correctness and footprint
credit at introduction. Quality preservation uses endpoint drops without adjusting for feature growth.
The current data provides no calibrated per-stage difficulty adjustment. Changes in these scores
describe performance under this formula and cannot establish general model equivalence.

## Tests with hard changes

The numbers on this page are those of the public tests. Tests installed in `kit/local` can bring their own (see
[the runbook](runbook.md)), and can mark change requests as hard:

- `change_weights` in their `points.yaml` can count some changes more in change correctness. With `old_points`, a comparison
  also shows each verdict with every change counted once, under the present and the earlier points, and says when a
  verdict holds under only some of them.
- The code before a hard change writes a database file, and the changed code must open it. If the older code cannot write it, the check counts
  as failed and is listed as blocked, on the scorecard and under "Not verified", because the fault may be older than
  the change. It is never also a regression.

## Collecting the missing 11 points

`fg images build` builds the evidence image on the installed scorer image. Its build caches
the Python wheels used in the archived snapshots. When a project needs a
version the image lacks, the scorer downloads it once into `runs/.packages/` and reuses it for that exact
`requirements.txt` only, so other runs keep the versions they were scored with. The download container reaches only
PyPI, installs prebuilt wheels and never runs project code; the tests still run offline. If a download fails, the run
is `incomplete`; `fg evidence <run>` tries again.

```sh
SCORER=$(uv run python -c 'from fg.eval.scorer import scorer_image; print(scorer_image())')
EVIDENCE=$(uv run python -c 'from fg.harness.images import image_tag; print(image_tag("evidence"))')
podman build --build-arg SCORER="$SCORER" -t "$EVIDENCE" kit/containers/evidence
uv run python -m fg evidence runs --jobs 4
uv run python -m fg compare runs --out reports/scoring-measured.md --json runs/scoring-measured.json
uv run python -m fg evidence runs --acceptance --jobs 4
uv run python -m fg compare runs --expanded --out reports/scoring-expanded.md --json runs/scoring-expanded.json
```

Both evidence commands also accept a single tagged run directory, or `--batch NAME` for one batch. The first runs the submission's
pytest suite under a private FastAPI probe. The second reruns the cumulative hidden suite at the
five maintenance tags. The initial build's base and ambiguity checks remain unchanged. Original
footprints, legacy cards and reviewer results remain in place. Use `score --profile expanded`
to select replayed acceptance for one run. The measured profile uses the acceptance results in the
footprints. New footprints can use the 45-case inventory. Existing ones retain their original 26.

Each probe uses a fresh temporary app copy and Python process inside an offline Podman
container. A snapshot first runs without an injected fault. Lost rooms and lost bookings
are also injected in SQLite itself, for tests that restart only the storage layer or a real server process. If no
test restarts anything, or a restart test never stored that kind of data, those faults earn zero. An app that opens
its database again for every request has not restarted, so that alone earns nothing. Any other fault that no test exercises over HTTP is `unmeasured`: the
rule may be tested directly in Python, which the probe cannot see. It is left out of the percentages and listed on the
scorecard. More than two unmeasured faults out of 16 make the run incomplete, and so do more
than two earlier faults that could not be measured again on the final code. For faults exercised by the control, the worker replays the suite with one
altered API response behavior at a time. A detection requires a new test-call failure in
a test that encountered the altered behavior. Failures already present in the control earn
no credit. Test setup failures alone do not count as detections. If the project's own tests cannot load or finish at a
stage, they catch nothing there when the app is broken too. When the app does start, the run is `incomplete` until someone
checks and records `own_tests_fail`. Other execution and timeout errors fail the measurement. Inspect per-stage results in
`stage-evidence/` and the combined `test-evidence.json` under each run.
While a replay is unfinished, `acceptance-replay/PENDING` marks it, and `fg batch list` shows the batch as "needs scoring".
Runs rejected in `review.yaml` are not measured.

`fg compare` refuses runs measured with different probes or images. It compares the image of each measurement (the
build's, each change request's, the final code's and the evidence) and names the free command that repeats it. Repeating
`score-build` also repeats the static checks on the final code, and `score` then has to run again. A run whose image was
never recorded is listed under "Not verified". A finished run without a `card.json` is compared too, not skipped.

| Measurement | Points | Denominator |
|---|---:|---|
| Common fault detection | 4 | Six shared faults on the build |
| Maintenance tests | 5 | Two new faults per stage, one point per stage |
| Regression detection | 2 | Fourteen earlier faults replayed on the final submission |

These are behavioral probes of the submitted in-process FastAPI tests. Coverage
provided exclusively by unit tests is reported as unmeasured, not as missing.
They measure what the entire suite catches at each tag. They do not attribute a detection
to a specific newly written test. With two faults per change the resolution is coarse.
A high score should be interpreted alongside the independent hidden acceptance results.

The scorer also accepts imported measurements from the same protocol in this format:

```json
{
  "common_faults": 80,
  "regression_tests": 75,
  "maintenance_tests": {"CR1": 100, "CR2": 75, "CR3": 80, "CR4": 90, "CR5": 60}
}
```

Use the same behavioral faults for each build. Measure detection of prior-feature regressions
by the final suite separately from detection of new feature faults by each stage's updated tests.
Record zero when no relevant tests exist. Leave unavailable evidence missing.

The historical profile substitutes raw build mutation percentage for the six missing test-strength
points. For five maintenance points it credits each stage with a changed Python test file matching
`test_*.py` or `*_test.py`. A deletion or rename can also qualify. This measures activity only.
The report shows the possible full-score range by varying all 11 unmeasured points from zero to full.
Never pool the two profiles. Weights and proxy choices were made after seeing these runs.
