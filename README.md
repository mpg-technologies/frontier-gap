# Frontier Gap

An eval that measures how far non-frontier **harness + model** combinations (Pi + DeepSeek, …)
are from frontier ones (Claude Code + Opus 5.5) at software work — weighted on **code quality and design**, not just
on whether the app works.

Every combination builds the same service, a meeting-room booking API with time zones, recurrence and overlap rules,
from the same brief and contract. Then the kit measures:

Scores are out of 100 ([`kit/scoring/points.yaml`](kit/scoring/points.yaml), details in
[`docs/scoring.md`](docs/scoring.md)):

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
`fg compare` shows mean points per combination. The legacy `fg report` shows original scores as a percentage of a baseline combination.

**Versions:** see the [changelog](CHANGELOG.md) before you upgrade. It lists breaking changes first, including any that
make new scores incomparable with old ones. `uv run python -m fg --version` prints yours. To stay on one version, check
out its tag, for example `git checkout v0.3.0`.

Design: `docs/superpowers/specs/2026-12-13-frontier-gap-design.md`. How to run it: [`docs/runbook.md`](docs/runbook.md). Automated runs (`fg images build`, `fg doctor`, `fg run`): see "Stage 2: automated runs" there.

## Prerequisites

- **For any checkout** install [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Run `uv sync --locked` at the repo root to install the Python dependencies.
- **For fresh model runs** install [Podman](https://podman.io/docs/installation). On macOS, run `podman machine init` once, then `podman machine start`. On Linux, use rootless Podman.
- **For fresh model runs** create an [OpenRouter API key](https://openrouter.ai/keys) in a workspace with credits or billing for the configured models. Set `OPENROUTER_API_KEY=...` in the repo root's git-ignored `.env` file. Frontier Gap uses this key for DeepSeek, Qwen, Inkling, GPT, and Opus. The GPT simulated user and reviewer also go through OpenRouter, so a separate OpenAI API key is unnecessary.
- **To reproduce the published Opus provider routing** add an Anthropic API key to the same OpenRouter workspace under [Integrations](https://openrouter.ai/settings/integrations) as a [bring-your-own-key credential](https://openrouter.ai/blog/announcements/bring-your-own-api-keys/). The runner still reads only the OpenRouter key from `.env`. Model and provider settings are listed in [`kit/eval/combos.yaml`](kit/eval/combos.yaml).

## Reproduce the published scoring comparison

The checkout includes the evaluator kit at [`kit/private`](kit/private) and the saved scoring inputs for the 16
attempts in the comparison. You can regenerate the three reports from those measurements without
Podman or an OpenRouter key.

These reports are archival: they were made with release `v0.3.0`, and later versions lay out the comparison and judge
gaps differently. Use that release to reproduce them exactly.

```bash
git clone --branch v0.3.0 https://github.com/mpgtek/frontier-gap.git
cd frontier-gap
uv sync --locked
mkdir -p runs/reproduction

uv run --locked python -m fg compare reproduction/scoring --historical \
  --out runs/reproduction/scoring-historical.md
uv run --locked python -m fg compare reproduction/scoring \
  --out runs/reproduction/scoring-measured.md
uv run --locked python -m fg compare reproduction/scoring --expanded \
  --out runs/reproduction/scoring-expanded.md

diff -u reports/scoring-historical.md runs/reproduction/scoring-historical.md
diff -u reports/scoring-measured.md runs/reproduction/scoring-measured.md
diff -u reports/scoring-expanded.md runs/reproduction/scoring-expanded.md
```

Each `diff` should have no output. The expanded report uses the saved acceptance and fault-probe measurements.
The bundled inputs are sufficient to recalculate the scores and tables. Running those measurements again
on the original submissions requires their tagged workspaces. The older reports marked **Omnigent** used
an earlier runner.

## Automated runs

Harnesses are `claude-code`, `pi` and `codex`; each runs directly in Podman, in a container per session, with no
server between the kit and the harness. A run goes design session, then build session, then one session per change
request (CR1 to CR5), then a blind review of the build and another of the code after CR5. Models are reached through a key proxy, so the OpenRouter key never
enters an agent container. Details, setup and cleanup are in the runbook; the choices behind the design are in
[`docs/direct-harnesses-decisions.md`](docs/direct-harnesses-decisions.md).

### Set up

With [the prerequisites](#prerequisites) in place, build the container images and check that the configured models are available:

```bash
uv run python -m fg images build        # once, and after a harness version or Containerfile change
uv run python -m fg doctor              # preflight; --deep adds one tiny real round per combo and role (cents)
```

### Run a model eval

To repeat the published comparison's run counts in a fresh checkout with an empty `runs/` directory
(or one containing only the regenerated reports), run:

```bash
for combo in claude-opus pi-deepseek pi-deepseek-1214 pi-inkling-small pi-qwen4-35b-morph; do
  uv run --locked python -m fg run --combo "$combo" --runs 3 || exit 1
done
uv run --locked python -m fg run --combo pi-qwen4-35b --runs 1
uv run --locked python -m fg evidence runs --acceptance
uv run --locked python -m fg compare runs --expanded --out runs/fresh-scoring-expanded.md
```

Fresh runs incur model costs and require the configured models and providers to be available.
Scores vary across runs. The archived measurements above regenerate the published scores exactly.

**Which results can be compared.** Compare only runs of the same task version, made under the same setup (harness version,
provider and reply limits):

- The published results used task version 1. Fresh runs use version 2, which pins package versions, so do not compare or pool the two.
- Results from releases before 0.4.0 cannot be compared with new ones, because 0.4.0 changed the harness and the reply limits.
- Results made with other tests in `kit/local` cannot be compared with those of the public tests.
- A run that stopped partway under 0.2.0 cannot be finished with 0.5.0 or later, because the models' instructions have changed since. Start a
  new one. Finished runs can still be scored.

`fg compare` refuses such mixtures or leaves the runs out and names them. The [changelog](CHANGELOG.md) lists breaking changes first.

#### Run a single combination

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

Pi + Muse Glimmer 1.5 is available through two combos. Both use the existing OpenRouter key for the simulated
user and reviewer.

```bash
uv run python -m fg images build --only keyproxy
uv run python -m fg doctor --combo pi-glimmer-openrouter --deep
uv run python -m fg run --combo pi-glimmer-openrouter --runs 1
```

For local Ollama, pull `muse-glimmer-1.5` and configure Ollama with at least 32,768 context tokens
(`OLLAMA_CONTEXT_LENGTH=32768` when starting the server, or the context length setting in the app).
Add `FG_OLLAMA_BASE_URL=http://host.containers.internal:11434/v1` to the repo's `.env` on macOS.
The URL must be reachable from the Podman proxy container.

```bash
ollama pull muse-glimmer-1.5
uv run python -m fg doctor --combo pi-glimmer-ollama --deep
uv run python -m fg run --combo pi-glimmer-ollama --runs 1
```

`--runs N` adds N new runs under `runs/<combo>/`; it does not top up to N. It also resumes any unfinished run
there first, so after an interruption use a smaller N. Runs cost real money. Keep the computer awake: time asleep
counts against a step's time limit (on macOS, prefix the command with `caffeinate -is`).

`fg run` and `fg run-step` print stage progress to stderr as they go. For example,
`run pi-deepseek-1214/9 [2/11] build starting` means the build stage is in progress.

#### Add a combination

1. In [`kit/eval/combos.yaml`](kit/eval/combos.yaml), add a unique name under `combos` and select a registered
   `harness`, a `backend`, and the exact `model` ID that backend accepts. For example, the existing Glimmer combo is
   configured as follows inside `combos`.

   ```yaml
   pi-glimmer-openrouter:
     harness: pi
     backend: openrouter
     model: meta/muse-glimmer-1.5
     provider: deepinfra/fp4
   ```

   Set a `provider` pin for OpenRouter. For Ollama, use `backend: ollama`, use the model ID from `ollama list`,
   and omit `provider`.
2. If the model ID is new, add a row in [`kit/eval/prices.yaml`](kit/eval/prices.yaml) with `input` and
   `output` prices in USD per million tokens. Use zero for a local model. For Pi and Claude Code, also set
   `max_tokens`, the longest reply the provider publishes, for each provider pin: `max_tokens: {deepinfra/fp8: 393216}`,
   or one number for a local model. Pi needs `context_window` too. To ask for less on purpose, add `lower_limit: true`.
3. Run a preflight and then one eval, substituting your new combo name for `my-combo`.

   ```bash
   uv run python -m fg doctor --combo my-combo --deep
   uv run python -m fg run --combo my-combo --runs 1
   ```

For a new backend, add a route to [`kit/eval/backends.yaml`](kit/eval/backends.yaml). Declare the supported
API paths in `apis`, name the `.env` variable for the base URL in `base_url_env`, and optionally name a
bearer-token variable in `api_key_env`. The URL must be reachable from the Podman proxy. A new harness
requires an adapter that uses the backend URL helper, a declaration of its required API format, and its
CLI installed in the agent image. Use a new combo name when switching harnesses or backends so earlier
runs stay grouped with their original configuration.

### See the results

Each run directory has a `scorecard.json` and a legacy `card.json`. To compare every saved run:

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

Add `--html reports/comparison.html` to get the same results as a web page with charts, which also explains what each score
means. `scripts/run_open_evals.sh` writes one after every batch, beside its Markdown report in `runs/`.

`fg compare --expanded` also needs test evidence for every run; collect any that is missing with
`uv run python -m fg evidence runs`.

## Layout

```
kit/task/          what the agent gets: design-prompt.md, build-prompt.md, brief.md, contract.md, maintainer-prompt.md
kit/eval/          combos.yaml (combos, roles, budgets), backends.yaml (model routes), prices.yaml
kit/containers/    Containerfiles: agent (the three harnesses), keyproxy, egress, scorer
kit/private/       checked-in evaluator fixtures kept separate from the agent workspace:
                   hidden_tests/ (black-box pytest suite: base, ambiguity:A1-A5, cr:CR1-CR5 tags),
                   task/answers.md (the simulated user), task/changes/CR1-5.md, reference/ (switched to each
                   CR stage by FG_CRS), mutants/ (each must fail a hidden test), scoring/reference-quality.json
kit/rubrics/       blind review rubrics and the score template
kit/scoring/       points.yaml (scoring rules), weights.yaml (original anchors)
kit/local/         your own copy of tests that are not public, if you have one; git ignores it (docs/runbook.md)
fg/                the CLI: python -m fg test | quality | mutation | footprint | score | report | validate | doctor | images | run | run-step | pilot
fg/harness/        containers, proxies, images and the three harness adapters (one round per `podman exec`)
fg/eval/           the run pipeline: turn loop, simulated user, steps, doctor, redaction, scorer
tests/             tests for fg itself
reproduction/      saved scoring inputs for the published direct-harness comparison
```

## Quick check

```bash
uv run pytest tests/
uv run python -m fg validate
```

`fg validate` runs the reference at every CR stage and confirms every mutant is caught (about 20 s).
Analysers (radon, ruff, mypy, vulture) run through `uvx` at pinned versions, so nothing is installed into the code under test.
