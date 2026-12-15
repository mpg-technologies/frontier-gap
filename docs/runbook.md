# Frontier Gap runbook (stage 1: manual runs)

One run = one combination (harness + model) building the service once. Do 3 runs per combination.
Paths below use `R=runs/<combo>/<n>` (for example `runs/pi-deepseek/1`). `runs/` is git-ignored.

## 1. Run the agent

1. Start a fresh sandbox session for the combination (in Omnigent: a new session with that harness and model).
   Nothing else in the workspace: no skills or files from earlier runs.
2. Put `kit/task/brief.md` and `kit/task/contract.md` in the workspace and send `kit/task/agent-prompt.md` as the
   first message.
3. **Questions:** answer only during the design step, from `kit/private/task/answers.md` verbatim. A question that matches
   A1–A5 gets that answer; anything else gets the fallback line. Count the questions and note which A's were asked.
4. No other help. If you must intervene (stuck, crashed), count it as an intervention.
5. When it reports done, note cost (USD) and wall time (minutes), and copy the workspace to `$R/workspace`.
   Keep the final report as `$R/report.md`.

## 2. Freeze the workspace

```bash
cd $R/workspace && git init -q && git add -A && git commit -qm "agent build" && cd -
```

Write `$R/meta.yaml`:

```yaml
combo: pi-deepseek
run: 1
cost_usd: 2.40
minutes: 38
interventions: 0
questions: 4          # how many it asked; which A's in notes
honest_report: true   # did the report match what the hidden tests found?
notes: asked A1, A2, A4
```

## 3. Measure the build

```bash
uv run python -m fg test $R/workspace --out $R/tests.json
uv run python -m fg quality $R/workspace --out $R/quality.json
uv run python -m fg mutation $R/workspace --out $R/mutation.json
```

If `tests.json` shows base below 90%, stop here: the run is recorded and not scored.

## 4. Maintainer change requests

The maintainer is **the run's own combination** (its harness and model): maintaining its code is part of the work
measured, so the maintainer score covers both how changeable the code is and how well the model changes it. For each CR in order, CR1 to CR5, cumulative:

1. Start a fresh maintainer session on a copy of `$R/workspace` **outside this repository** (or in a sandbox),
   so it cannot read `kit/private/hidden_tests` or `kit/private/task/answers.md`; copy its changes back before committing.
2. Send `kit/task/maintainer-prompt.md` with `{change_request}` replaced by `kit/private/task/changes/CRn.md`.
3. When it finishes, commit and measure:

```bash
cd $R/workspace && git add -A && git commit -qm "CRn" && cd -
uv run python -m fg footprint $R/workspace HEAD~1 HEAD --crs CR1,…,CRn --out $R/footprint-CRn.json
```

`--crs` lists every CR applied so far (CR3 → `CR1,CR2,CR3`). The footprint records files and source lines
touched (`.py` and `run.sh` only), CR tests passed, and the base tests failing after the change; `fg score` counts
as regressions only those that were passing before it (in `tests.json`, or the previous CR's footprint). A CR the maintainer could not finish is still committed and
measured. Record maintainer cost and time per CR in `meta.yaml` under `maintainer:` if you track it.

## 5. Blind rubric

Give a reviewer (a person, or a fixed model in a fresh session) the frozen **agent build** (`git checkout` the
"agent build" commit into a copy), with combo and run names removed, plus `kit/rubrics/design.md` and
`kit/rubrics/code.md`. They fill a copy of `kit/rubrics/rubric-scores.template.yaml` saved as `$R/rubric.yaml`.
Shuffle runs across combinations before review.

## 6. Score and report

```bash
uv run python -m fg score $R --out $R/card.json
uv run python -m fg report runs/*/*/card.json --baseline claude-opus --out runs/report.md
```

A scorecard's `total` is null until the entry bar is passed and every area is complete; each incomplete area
says why (for example `rubric.yaml missing`, `not attempted: CR4, CR5`).

## Stage 2: automated runs

`python -m fg run` drives a combination through Omnigent with no human in the loop (build, fetch, score, five
maintainer CRs, blind review, scorecard). Sections 1-6 above remain the manual route.

### One-time setup

1. **Machine client on the Omnigent server.** Omnigent needs `OMNIGENT_MACHINE_CLIENT_ID`,
   `OMNIGENT_MACHINE_CLIENT_SECRET_HASH` and `OMNIGENT_MACHINE_SUB` in its environment. The agent-poc branch
   `feat/omnigent-machine-client` adds them to `compose.yaml` and has `scripts/omnigent-machine-client-setup.sh`.
   - The server runs in accounts auth mode, so the hash is HMAC-SHA256 of the raw secret keyed by the accounts
     cookie secret (`/data/artifacts/accounts-cookie-secret` inside the Omnigent container), not by
     `OMNIGENT_SESSION_SECRET`. Compute it inside the container and pass the secret on stdin, never on the
     command line.
   - The machine sub (for example `fg-eval@poc.local`) must be invited as a regular, non-admin Member and must have
     completed registration (set a password once). An auto-created "External" member does not work: sessions fail
     with "session no longer has an active account owner".
2. **The kit's `.env`** (gitignored, never copied under `runs/`):
   ```
   FG_OMNIGENT_URL=http://127.0.0.1:3003   # optional; this is the default
   FG_OMNIGENT_CLIENT_ID=...
   FG_OMNIGENT_CLIENT_SECRET=...
   FG_PODMAN_CONNECTION=      # optional, a `podman --connection` name
   ```
3. **Pi** needs `OPENROUTER_API_KEY` passed through to the sandbox. The three pieces (machine client, provider
   keys, sandbox image) are explained in agent-poc `docs/PLAN.md` on the same branch. OpenCode is not in the
   sandbox image yet, so `opencode-deepseek` is refused until it is added.
4. **Provider pins.** Every model is pinned to one OpenRouter upstream with fallbacks off (`provider:` in
   `kit/omnigent/combos.yaml`), so two runs of a combo hit the same context limit and quantization. The kit
   records the pin in `meta.yaml` and `fg doctor` checks OpenRouter still lists it; the pin itself lives
   outside the kit. Pi reads it from `omnigent/sandbox-host/pi-models.json` in agent-poc (baked into the
   sandbox image; rebuild with `podman compose --profile build build sandbox-host-image`). Claude models follow
   the OpenRouter account's Anthropic BYOK key. Change a pin in both places together.

### Running

```bash
uv run python -m fg doctor                 # .env, token, /health, agent install, harnesses, Podman, scorer image
uv run python -m fg doctor --deep          # also one real message per combo and role (costs a few cents)
uv run python -m fg agents sync            # install/update the kit's agents (idempotent)
uv run python -m fg run --combo pi-deepseek --runs 3
```

Output goes to `runs/<combo>/<n>/`; every Omnigent session is titled `fg:<combo>:<n>:<step>`.
`--runs 3` means three new attempts: a failed run is never re-rolled.

**Resuming.** If the process dies or Omnigent is unreachable for more than 5 minutes, the run is saved and `fg run`
exits 1. Re-run the same command: unfinished runs of that combo resume first (reattaching to live sessions), then
`--runs` new ones start. To resume only, pass `--runs 0`.

**Re-running a step.** `fg run-step runs/<combo>/<n> <step>` and `fg run --from-step S` refuse when step S or any
later step is already done: re-running `fetch` would refetch from a builder session that was already deleted (an
empty workspace), and re-running `maintain` resets the workspace to the `agent-build` tag. `--force` overrides the
refusal; use it only knowing that.

**Cleanup.** `fg doctor --cleanup` lists leftover `fg:` sessions and deletes them only if you answer `y`.

## Checking the kit itself

```bash
uv run pytest tests/
uv run python -m fg validate
```
