# Frontier Gap scoring v2

The [comparison](../reports/v1-vs-v2.md) uses the same saved submissions under both formulas.
`fg run` and `fg score` use v2 by default. The pipeline's score step collects the test evidence and writes
`card-v2.json` beside the v1 `card.json`, which v2 builds on. `fg report` still reads v1 cards. If evidence
collection fails (for example a submission pins a package the offline evidence image has not cached), the run
is kept and `card-v2.json` says `incomplete` with the reason. Use `--version v1` for the old score.

```sh
uv run python -m fg score runs/claude-opus/1 --version v2-historical
uv run python -m fg compare runs --historical --out reports/v1-vs-v2.md --json runs/v2-historical.json
```

For full measurements use `--version v2` on a single run or omit `--historical` on compare.
The comparison checks saved v1 totals against fresh calculations. It reads each
`<root>/<combo>/<run>/card.json` and sibling measurements. Use a root with one experiment design.
Runs without a v1 card are outside the comparison. Incomplete measurements produce a nonzero exit.
No agent code or model calls are needed for scoring.

## Points

The [v2 weights](../kit/scoring/weights-v2.yaml) specify points and expected test counts.
The 90% initial base gate remains. The report shows paired means and a separate delivery
mean that assigns zero to below-gate builds and excludes incomplete measurements.
Check failed attempts for infrastructure issues before interpreting delivery.

| Area | Points | Calculation |
|---|---:|---|
| Correctness | 20 | Mean of initial and final base pass rates |
| Requirements | 5 | Half for unique topics matched in design, half for acceptance averaged across topics and both endpoints |
| Maintenance | 30 | Breakdown below |
| Static quality | 15 | Mean of initial and final v1 metric scores |
| Design | 10 | Mean of initial and final design reviews |
| Code | 10 | Mean of initial and final code reviews |
| Test strength | 10 | 4 for raw initial mutation percentage, 4 for common fault detection, 2 for regression test effectiveness |

The raw mutation percentage has no 80% ceiling. Missing or failing submitted tests receive zero
for mutation. Unavailable measurements leave a run incomplete. Historical data inherits the
original mutation runner's treatment of timeouts and hidden test execution. Inventory checks
cannot retrospectively prove every test ran. Static and footprint anchors come from v1.

## Maintenance

| Component | Points | Calculation |
|---|---:|---|
| Change correctness | 9 | Mean pass percentage for each change when introduced |
| Regression avoidance | 7 | Fraction of stages with no previously passing base, ambiguity or earlier change test failing |
| Quality preservation | 6 | 100 minus the mean positive drop across static, design and code scores |
| Maintenance tests | 5 | Mean independently measured test effectiveness over five stages |
| Footprint | 3 | Mean v1 line and file score per stage multiplied by that change's pass fraction |

An unresolved regression counts at every stage until fixed. An initial failure becomes eligible for
regression tracking once it passes. A never-completed feature loses change correctness and footprint
credit at introduction. Quality preservation uses endpoint drops without adjusting for feature growth.
The current data provides no calibrated per-stage difficulty adjustment. Changes in these scores
describe performance under this formula and cannot establish general model equivalence.

## Evidence and historical estimates

## Collecting the missing 11 points

`fg images build` builds the evidence image on the installed scorer image. Its build caches
the Python wheels used in the archived snapshots. New dependencies require additional
cached wheels. Change the image tag or rebuild it when changing dependencies.

```sh
SCORER=$(uv run python -c 'from fg.eval.scorer import scorer_image; print(scorer_image())')
podman build --build-arg SCORER="$SCORER" -t localhost/fg-evidence:1 kit/containers/evidence
uv run python -m fg evidence runs --jobs 4
uv run python -m fg compare runs --out reports/v2-measured.md --json runs/v2-measured.json
uv run python -m fg evidence runs --acceptance --jobs 4
uv run python -m fg compare runs --expanded --out reports/v2-expanded.md --json runs/v2-expanded.json
```

Both evidence commands also accept a single tagged run directory. The first runs the submission's
pytest suite under a private FastAPI probe. The second reruns the cumulative hidden suite at the
five maintenance tags. The initial build's base and ambiguity checks remain unchanged. Original
footprints, v1 cards and reviewer results remain in place. Use `score --version v2-expanded`
to select replayed acceptance for one run. Ordinary v2 uses the acceptance results in the
footprints. New footprints can use the 45-case inventory. Existing ones retain their original 26.

Each probe uses a fresh temporary app copy and Python process inside an offline Podman
container. A snapshot first runs without an injected fault. A fault that no test exercises
earns zero. For faults exercised by the control, the worker replays the suite with one
altered API response behavior at a time. A detection requires a new test-call failure in
a test that encountered the altered behavior. Failures already present in the control earn
no credit. Test setup failures alone do not count as detections. Unexpected collection,
execution and timeout errors fail the measurement. Inspect per-stage results in
`evidence-v2/` and the combined `test-evidence-v2.json` under each run. Keep these private.
Use the same probe version and scorer image for comparisons.

| Measurement | Points | Denominator |
|---|---:|---|
| Common fault detection | 4 | Six shared faults on the build |
| Maintenance tests | 5 | Two new faults per stage, one point per stage |
| Regression detection | 2 | Fourteen earlier faults replayed on the final submission |

These are behavioral probes of the submitted in-process FastAPI tests. They can miss
coverage provided exclusively by unit tests, direct database checks or external servers.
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
