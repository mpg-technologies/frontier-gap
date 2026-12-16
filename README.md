# Frontier Gap

An eval that measures how far non-frontier **harness + model** combinations (Pi + DeepSeek, …)
are from frontier ones (Claude Code + Opus 5.5) at software work — weighted on **code quality and design**, not just
on whether the app works.

Every combination builds the same service, a meeting-room booking API with time zones, recurrence and overlap rules,
from the same brief and contract. Then the kit measures:

| Area | Weight | How |
|---|---|---|
| Entry bar | gate | ≥ 90% of base hidden black-box tests pass (HTTP only, against `kit/task/contract.md`) |
| Maintainer test | 35% | The same combination applies 5 change requests; small footprints, no regressions, CR tests passing score high |
| Static quality | 20% | Complexity, function length, duplication, lint, type errors, dead code, single-use abstractions, size |
| Design doc rubric | 15% | Blind, anchored 1/3/5 (`kit/rubrics/design.md`) |
| Test strength | 15% | Mutation score of the agent's own tests |
| Code review rubric | 15% | Blind, anchored 1/3/5 per principle: DRY, SRP, KISS, YAGNI, extensibility, errors, naming, testability |

Recorded but not weighted: planted ambiguities caught (A1–A5), cost, wall time, interventions, report honesty, and
static quality and both rubrics measured again on the code after the last change request.
Results are shown as % of a baseline combination, with the spread over 3 runs.

Design: `docs/superpowers/specs/2026-12-13-frontier-gap-design.md`. How to run it: [`docs/runbook.md`](docs/runbook.md). Automated runs (`fg images build`, `fg doctor`, `fg run`): see "Stage 2: automated runs" there.

## Automated runs

Harnesses are `claude-code`, `pi` and `codex`; each runs directly in Podman, in a container per session, with no
server between the kit and the harness. A run goes design session, then build session, then one session per change
request (CR1 to CR5), then a blind review of the build and another of the code after CR5. Models are reached through a key proxy, so the OpenRouter key never
enters an agent container. Details, setup and cleanup are in the runbook; the choices behind the design are in
[`docs/direct-harnesses-decisions.md`](docs/direct-harnesses-decisions.md).

```bash
uv run python -m fg images build        # once, and after a harness version or Containerfile change
uv run python -m fg doctor              # preflight; --deep adds one tiny real round per combo and role (cents)
uv run python -m fg run --combo pi-deepseek --runs 3
```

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
