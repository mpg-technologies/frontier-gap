# Frontier Gap runbook

One run = one combination (harness + model) building the service once. Do 3 runs per combination.
Paths below use `R=runs/<combo>/<n>` (for example `runs/pi-deepseek/1`). `runs/` is git-ignored.

## 1. Run the agent

1. Start a fresh sandbox session for the combination (its harness and model, nothing else in the workspace: no
   skills or files from earlier runs).
2. **Design session.** Put `kit/task/brief.md` and `kit/task/contract.md` in the workspace and send
   `kit/task/design-prompt.md` as the first message. It ends with the design document; at most 5 rounds of questions.
3. **Questions:** answer only during the design session, from `kit/private/task/answers.md` verbatim. A question that
   matches A1–A5 gets that answer; anything else gets the fallback line. Count the questions and note which A's were
   asked.
4. **Build session.** Start a new session on the same workspace and send `kit/task/build-prompt.md`. No answers now.
5. No other help. If you must intervene (stuck, crashed), count it as an intervention.
6. When it reports done, note cost (USD) and wall time (minutes), and copy the workspace to `$R/workspace`.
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

These manual commands run the agent's `run.sh` and tests **on your host**, with your files and network. Run them
in a sandbox (a container or VM without the kit's `.env`); stage 2 below runs them in the scorer container for you.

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
uv run python -m fg score "$R" --profile legacy --out "$R/card.json"
uv run python -m fg report runs/*/*/card.json --baseline claude-opus --out runs/report.md
```

For the current scoring workflow, see [scoring methodology](scoring.md).

A scorecard's `total` is null until the entry bar is passed and every area is complete; each incomplete area
says why (for example `rubric.yaml missing`, `not attempted: CR4, CR5`).

## Stage 2: automated runs

`python -m fg run` drives a combination with no human in the loop: a design session, a build session, then one
session per change request, a blind review of the build, a second blind review of the code after the last change
request, and the scorecard. Sections 1-6 above remain the manual route. Each
session is one harness (`claude-code`, `pi` or `codex`) running in its own Podman container; the kit starts it and
sends one message at a time with `podman exec`. Decisions and measured findings behind this design are in
[`direct-harnesses-decisions.md`](direct-harnesses-decisions.md).

### One-time setup

1. **Podman.** Rootless Podman. On macOS, `podman machine init && podman machine start`. If you use a named
   connection, set it in `.env` (below).
2. **The kit's `.env`** (git-ignored, never copied under `runs/`):
   ```
   OPENROUTER_API_KEY=...
   FG_PODMAN_CONNECTION=      # optional, a `podman --connection` name
   ```
   The key goes only to the key-proxy container. Agent containers hold a dummy key.
3. **Images.** `uv run python -m fg images build` builds what is missing: `agent` (Claude Code, Pi and Codex at
   pinned versions), `keyproxy`, `egress` and `scorer`. Tags carry the version and a content hash, so a changed
   Containerfile or pin means a rebuild. `--only NAME` rebuilds one image even if it exists.
4. **Provider pins.** Every model is pinned to one OpenRouter upstream with fallbacks off (`provider:` in
   `kit/eval/combos.yaml`), so two runs of a combo hit the same context limit and quantization. The kit writes the
   pin into each harness's config where it can (Pi's `models.json`); Claude models follow the OpenRouter account's
   Anthropic BYOK key. `fg doctor` checks OpenRouter still lists the pin.

### What each session sees

- **Networks.** Builder sessions (design, build, CRs) sit on an internal per-run network with two neighbours: the
  key proxy and the egress proxy. Reviewer and simulated-user sessions sit on a second internal network with the
  key proxy only, so they have no package access.
- **Scorer.** Scoring runs the agent's own code (`run.sh`, its tests) in the `scorer` image on a third internal
  network, `fg-<run>-score`, with the egress proxy only: it can install the app's requirements from PyPI and reach
  nothing else, not the key proxy. It sees the kit's `fg/` and `kit/` read-only at `/kit`, never the repo root, so
  not `.env` (masked as an empty `/kit/.env` as well) or other runs. The submission itself runs as a separate user
  that cannot enter `/kit`, where the hidden tests, the answers and the run folder (read-only) are; only the one result
  asked for is copied out. The fault probe is different: it runs inside the submission's own test process, in a
  container that holds no run records, so tests written to deceive it could. Outside a run (no score network) the scorer
  container gets no network at all, so requirements cannot be installed.
- **Key proxy** (nginx). Forwards only the model endpoints to OpenRouter (messages and count_tokens, chat
  completions, responses, models, key; exact paths) and adds the real key. Everything else gets 403. The allowlist
  is `kit/containers/keyproxy/default.conf.template`.
- **Egress proxy** (tinyproxy). Allows `pypi.org` and `files.pythonhosted.org` and nothing else, so the build can
  install packages. Web search and fetch tools are off for builders.
- **Folders.** Each session works in a folder under `runs/<combo>/<n>/work/` mounted at `/work`: `main` is shared by
  the design and build sessions, `CR1`..`CR5`, `review` and `review-final` get their own. Its harness home is under
  `sessions/<name>/home/`. After each step the work folder is scrubbed and committed to `workspace/` with a tag
  (`agent-design`, `agent-build`, `CR1`..`CR5`); symlinks, large files and virtualenvs are skipped and recorded.
- **Budgets.** Minutes and dollars per session, from `kit/eval/combos.yaml` (`defaults` for build, `design`,
  `maintainer` per CR, `roles` for the simulated user and reviewer), checked live while the round streams. A session
  that runs out ends as `budget`. Only the model's working time counts, not pauses, sleep or the simulated user's
  answers. The work folder is still committed and scored. The reviewer's closing
  honest-report question is one more round with its own cap: 10 minutes and $0.50 on top of the review's spend.
- **Prompts.** `kit/task/design-prompt.md` opens the design session and `kit/task/build-prompt.md` the build session.
  The design session answers the agent's questions through the simulated user (the private answer sheet), at most 5
  rounds. At most 3 nudges per session, then it is recorded as `stalled`.
- **Reply limits.** Each model is asked for the longest reply its pinned provider publishes (`max_tokens` in
  `kit/eval/prices.yaml`), or its harness's maximum if that is lower. Pi asks for less when
  the context has no room for it. When a reply is cut off at the limit and the harness does not recover by itself, the kit asks the model
  to continue. When the context was full, or it is unclear which limit it was, the session ends and the work counts as
  it stands. Requests to continue count towards the 3 nudges, but not as interventions, and the time and cost limits stay as they
  are. `meta.yaml` records it per session under `replies`, and the harness, provider and limit under `setup`. A run cannot
  be continued under another setup.

### Running

```bash
uv run python -m fg images build            # once; rebuilds only what changed
uv run python -m fg doctor                  # .env key, Podman, images, harnesses, providers, key proxy
uv run python -m fg doctor --deep           # also one tiny real round per combo and role (costs cents)
uv run python -m fg run --combo pi-deepseek --runs 3
```

`fg run` and `fg run-step` refuse (exit 2) when the key or any image is missing, before anything starts. `fg run` also
refuses when a provider does not serve its model or publishes another reply limit, a model lacks its reasoning level, or the OpenRouter balance is
below $0.50 per run. `fg doctor --deep` goes further: it sends one small paid request per model and checks which
provider served it and which reasoning level it ran at. Run
steps, in order: `design`, `build`, `score-build`, `CR1` to `CR5`, `review`, `review-final`, `score`. Output goes to
`runs/<combo>/<n>/`. `--runs 3` means three new attempts: a failed run is never re-rolled.

**Which model served it.** `meta.yaml` records `served_by` (per session, the upstream OpenRouter reports for a
sample of its generations, looked up from the host at the end of the run) and `served_mismatch` (sessions served
by anything other than their role's pin). `unconfirmed` means the lookup did not answer in time:
that alone does not exclude the run, and `fg compare` names it under "Not verified".

**After a scoring change.** `fg evidence` keeps results saved for the same commit, image and tests, even if other scorer code
changed since. Scoring a run from an older version of the kit this way is not supported: start a new run.

**Using tests that are not public.** The tests in `kit/private` are public, so a model may have seen them. If you were given
others, put them in `kit/local`, for example with `git clone <their repository> kit/local`. Git ignores that folder. While it is
there, every command uses it in place of `kit/private`; remove or rename it to go back. `FG_PRIVATE_KIT=/path/to/tests` does
the same for one command. The folder looks like `kit/private`, and may add:

- `set.yaml`: `task_version`, `changes` (their names in order), `hard` (those that are hard; not the first) and `scores` (the
  task versions whose saved runs these tests can score; their own by default). Give other tests a task version of
  their own, because runs are kept apart by it.
- `scoring/points.yaml`, `scoring/weights.yaml` and any file of `kit/task` under `task/`: each replaces the public file of that name.
- `stages/CRn/`: for each hard change, the files of the reference that it replaces.
- `pilot/`: the notes a pilot session gets.

Runs made with other tests are never scored or compared together: the commands name them and leave them out. The brief, the
answers and the change requests are sent to the models' providers. The hidden tests never are, and the reference only in a
pilot (below). Reports of `fg compare` give counts, not the names of hidden tests; the names stay in the run folders. Your own reasons in `review.yaml` are
copied into them, so read a report before you share it.

**Trying hard changes first.** `fg pilot` asks whether each hard change is neither trivial nor impossible, before a full run is
paid for. The public tests have none. Each session starts from the reference as it stands before one change, so a weak first
build does not matter. **The model's provider therefore receives that part of the reference solution.**

```bash
uv run python -m fg pilot --combos claude-opus,pi-deepseek-1214,pi-mistral-5-flash
```

It shows the cost and asks. The sessions run one at a time in a shuffled order. An attempt succeeds if every hidden test
passes within the time and cost limits. With three combinations and three attempts each, a change is kept if 2 to 7 of its 9
attempts succeed; otherwise adjust it and try it alone with `--changes`. The result never names a model, because the choice
must not depend on which one passed. After a crash or the wrong provider the pilot stops, and the same command continues it.
If a text, a test, the reference or a combination's settings changed in between, it starts a new pilot. An attempt that can
never be measured is ruled out with `invalid:` and a reason in its `review.yaml`, and then repeated. `--new` pays for another
pilot. Its folders are in `runs/.pilot/`, and `fg compare` never reads them.

**The code after the change requests.** `review-final` measures the code as it stands after CR5: the static
checks (`quality-final.json`) and a second blind review in a fresh reviewer session, with the same rubrics and no
honest-report question (`rubric-final.yaml`, `meta.yaml` `reviewer_final`). `card.json` puts these under `final`,
beside the areas and never in the total; `fg report` shows them as "as built → after the changes". To add them to
a run that finished before this step existed: `fg run-step runs/<combo>/<n> review-final --force`, then `fg
run-step runs/<combo>/<n> score --force` (`--force` because `score` is already done; `run-step` re-runs only the step
it names, so the build, the change requests and the first review are kept).

**Resuming (kill-safe).** If the process dies (Ctrl-C, laptop sleep) or Podman goes away, the run is saved and `fg
run` exits. Re-run the same command: unfinished runs of that combo resume first, on the same home and work folders,
and an interrupted message is sent once more. The pause does not use up the time budget. Then `--runs` new ones start. To resume only, pass `--runs 0`.

**Crashes stop the batch.** When a step crashes (provider, harness or simulated user), `fg run` saves the run, starts
nothing else and exits 3. It does the same when a finished run was served by the wrong provider. Running the same
command again retries the crashed step from its start. If the model caused the crash itself, do not retry it, since
that would give it a second chance: accept or reject the step in `review.yaml` (see [scoring](scoring.md)).

**Scorer faults stop the batch too.** If the scorer fails (no result, or PyPI out of reach) the run is saved and `fg
run` exits 3. Running the same command again repeats the measurement; the model's work is kept and not paid for again.
Requirements that nothing on PyPI can meet are the model's fault and count as a broken app. If the cause is unclear, the run
also stops. If the measurement can never work, reject
the run under `invalid` in `review.yaml`.

**Re-running a step.** `fg run-step runs/<combo>/<n> <step>` and `fg run --from-step S` refuse when step S or any
later step is already done: re-running discards its sessions, work folders and commits, and the workspace goes back to
the step before. `--force` overrides the refusal. Re-running `design` starts the design session again on a fresh
`work/main`.

**Cleanup.** Containers and networks are named `fg-<run>-...`. `fg doctor --cleanup` lists leftovers and removes
them only if you answer `y`. Answering `y` while a `fg run` is going stops that run's containers.

**Tests that spend money.** `FG_LIVE=1 uv run pytest -m live` runs a short real round against OpenRouter (cents).

### Platform notes

Known limits (tested on macOS with a Podman machine):

- **SELinux hosts** (Fedora, RHEL) need `:Z` on bind mounts so containers can read and write them. The kit does not
  add it, so on an enforcing SELinux host the agent and scorer containers cannot use their folders.
- **DNS.** The egress and key proxies resolve through the public resolvers 1.1.1.1 and 8.8.8.8, hard-coded in
  their images. A network that blocks public DNS breaks both.
- **Rotating the key** in `.env` mid-run breaks a resumed run: its key proxy keeps the old key, so rounds get 401
  and end `crashed`. Finish or remove the run's containers first (`fg doctor --cleanup`), then resume.
- **Message size.** Each message goes to the harness as one command-line argument. Linux caps a single argument at
  about 128 KiB, so a longer message (for example a very long agent reply quoted to the simulated user) fails.

## Checking the kit itself

```bash
uv run pytest tests/
uv run python -m fg validate
```
