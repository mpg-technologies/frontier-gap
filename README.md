# Frontier Gap

An eval that measures how far non-frontier **harness + model** combinations (Pi + DeepSeek, …)
are from frontier ones (Claude Code + Opus 5.5) at software work — weighted on **code quality and design**, not just
on whether the app works.

Every combination builds the same service, a meeting-room booking API with time zones, recurrence and overlap rules,
from the same brief and contract. Then the kit measures:

These are the v2 points, out of 100 ([`kit/scoring/weights-v2.yaml`](kit/scoring/weights-v2.yaml), details in
[`docs/scoring-v2.md`](docs/scoring-v2.md)):

| Area | Points | How |
|---|---|---|
| Entry bar | gate | ≥ 90% of base hidden black-box tests pass (HTTP only, against `kit/task/contract.md`) |
| Maintenance | 30 | The same combination applies 5 change requests: change correctness (9), no regressions (7), quality preserved (6), maintenance tests catch faults (5), small footprint (3) |
| Correctness | 20 | Base hidden tests passed, on the first build and after the last change |
| Static quality | 15 | Complexity, function length, duplication, lint, type errors, dead code, single-use abstractions, size |
| Design doc rubric | 10 | Blind, anchored 1/3/5 (`kit/rubrics/design.md`) |
| Code review rubric | 10 | Blind, anchored 1/3/5 per principle: DRY, SRP, KISS, YAGNI, extensibility, errors, naming, testability |
| Test strength | 10 | Mutation score of the agent's own tests (4), common faults caught (4), regressions caught (2) |
| Requirements | 5 | Planted ambiguities (A1–A5): half for asking about them, half for passing their tests |

Static quality and both rubrics are measured on the build and again after the last change request, then averaged.
Recorded but not weighted: cost, wall time, interventions and report honesty.
`fg compare` shows mean points per combination; `fg report` still shows v1 scores as % of a baseline combination.

Design: `docs/superpowers/specs/2026-12-13-frontier-gap-design.md`. How to run it: [`docs/runbook.md`](docs/runbook.md). Automated runs (`fg images build`, `fg doctor`, `fg run`): see "Stage 2: automated runs" there.

## Automated runs

Harnesses are `claude-code`, `pi` and `codex`; each runs directly in Podman, in a container per session, with no
server between the kit and the harness. A run goes design session, then build session, then one session per change
request (CR1 to CR5), then a blind review of the build and another of the code after CR5. Models are reached through a key proxy, so the OpenRouter key never
enters an agent container. Details, setup and cleanup are in the runbook; the choices behind the design are in
[`docs/direct-harnesses-decisions.md`](docs/direct-harnesses-decisions.md).

### Set up

Put `OPENROUTER_API_KEY=...` in `.env` at the repo root, start the Podman machine, then:

```bash
uv run python -m fg images build        # once, and after a harness version or Containerfile change
uv run python -m fg doctor              # preflight; --deep adds one tiny real round per combo and role (cents)
```

### Run a model eval

Each command runs one combo from [`kit/eval/combos.yaml`](kit/eval/combos.yaml).

Claude Code + Claude Opus 5.5 (the baseline):

```bash
uv run python -m fg run --combo claude-opus --runs 5
```

Pi + DeepSeek V4.1 Flash, 1017 release:

```bash
uv run python -m fg run --combo pi-deepseek --runs 5
```

Pi + DeepSeek V4.1 Flash, 1214 release:

```bash
uv run python -m fg run --combo pi-deepseek-1214 --runs 5
```

Pi + Qwen4 35B, served by Morph:

```bash
uv run python -m fg run --combo pi-qwen4-35b-morph --runs 5
```

Pi + Qwen4 35B, served by DeepInfra:

```bash
uv run python -m fg run --combo pi-qwen4-35b --runs 5
```

Pi + Inkling 2 Small:

```bash
uv run python -m fg run --combo pi-inkling-small --runs 5
```

`--runs N` adds N new runs under `runs/<combo>/`; it does not top up to N. It also resumes any unfinished run
there first, so after an interruption use a smaller N. Runs cost real money. Keep the computer awake: time asleep
counts against a step's time limit (on macOS, prefix the command with `caffeinate -is`).

### See the results

Each run directory has `card-v2.json` (v2) and `card.json` (v1). To compare every saved run:

```bash
uv run python -m fg compare runs --out reports/comparison.md
```

Runs made with different versions of the hidden tests cannot be compared this way. Replay the current tests on
all of them first:

```bash
uv run python -m fg evidence runs --acceptance
```

```bash
uv run python -m fg compare runs --expanded --out reports/comparison.md
```

`fg compare --expanded` also needs test evidence for every run; collect any that is missing with
`uv run python -m fg evidence runs`.

## Layout

```
kit/task/          what the agent gets: design-prompt.md, build-prompt.md, brief.md, contract.md, maintainer-prompt.md
kit/eval/          combos.yaml (combos, roles, budgets), prices.yaml
kit/containers/    Containerfiles: agent (the three harnesses), keyproxy, egress, scorer
kit/private/       git submodule of a private repo (the answers, kept out of the public repo):
                   hidden_tests/ (black-box pytest suite: base, ambiguity:A1-A5, cr:CR1-CR5 tags),
                   task/answers.md (the simulated user), task/changes/CR1-5.md, reference/ (switched to each
                   CR stage by FG_CRS), mutants/ (each must fail a hidden test), scoring/reference-quality.json
kit/rubrics/       blind review rubrics and the score template
kit/scoring/       weights.yaml (anchors)
fg/                the CLI: python -m fg test | quality | mutation | footprint | score | report | validate | doctor | images | run | run-step
fg/harness/        containers, proxies, images and the three harness adapters (one round per `podman exec`)
fg/eval/           the run pipeline: turn loop, simulated user, steps, doctor, redaction, scorer
tests/             tests for fg itself
```

## Quick check

```bash
uv run pytest tests/
uv run python -m fg validate
```

Without the private kit, `pytest` still runs (placeholders stand in for the answer sheet and change requests),
but `fg test`, `footprint`, `validate`, `run` and `run-step` need it: `git submodule update --init`, with access to
the private repo.

`fg validate` runs the reference at every CR stage and confirms every mutant is caught (about 20 s).
Analysers (radon, ruff, mypy, vulture) run through `uvx` at pinned versions, so nothing is installed into the code under test.

## Scoring v2

New runs are scored with v2: the score step collects test evidence and writes `card-v2.json` beside the v1
`card.json`, and `fg score` defaults to v2 (`--version v1` for the old score). `fg report` still reads v1 cards. See [v2 methodology and commands](docs/scoring-v2.md)
and the [paired historical comparison](reports/v1-vs-v2.md). Historical estimates use proxies
for 11 points of test evidence unavailable in the original runs.

Use [offline evidence collection](docs/scoring-v2.md#collecting-the-missing-11-points) to
measure each eligible build and its five maintenance stages. The expanded acceptance
suite can also be replayed independently on the saved Git tags.
