# Changelog

Frontier Gap uses [semantic versioning](https://semver.org/). Before 1.0, a new minor version (0.**3**.0) can contain
breaking changes and a patch (0.3.**1**) never does. Breaking changes come first in each entry. Here, "breaking" also covers
anything that makes new scores incomparable with old ones.

The task given to models has its own version, `TASK_VERSION`. Runs from different task versions are never compared.

## [0.6.0] - 2026-12-28

Scores do not change: new runs can be compared with those of 0.5.0 made under the same setup.

### Added

- **A web page with the results.** `fg compare --html PAGE.html` draws the comparison: who is ahead and whether the lead is real,
  scores by area, every run, change requests, code quality before and after the changes, cost and time. It explains every
  number in plain words. The page is one file, works offline and is made without a model. Like the Markdown report, it
  never names hidden tests.
- `scripts/run_open_evals.sh` writes this page beside its Markdown report after every batch.

## [0.5.0] - 2026-12-28

### Breaking changes

- **A run that stopped partway under 0.2.0 cannot be finished with this version.** The instructions given to the models changed in 0.3.0
  (task version 2). Finishing such a run now would do its first half under the old instructions and the rest under the new ones, so
  `fg run` and `fg run-step` refuse and say why. Start a new run instead. Finished runs are not affected and can still be scored.
  Runs that stopped partway under 0.3.0 or 0.4.0 are not blocked by this.

Scores do not change: new runs can be compared with those of 0.4.0 made under the same setup. Results from before 0.4.0 cannot be
compared with new ones; see the README.

### Added

- **Other tests can take the place of the public ones.** Put them in `kit/local`, which git ignores. They name their own change
  requests and can bring their own points, limits and task text. Without them nothing changes: the five public change
  requests, points and scores stay as they were. See `docs/runbook.md`.
- Such tests can mark change requests as hard. A hard one can count more, must open a database written by the version before
  it, and can be tried on the reference with `fg pilot` before a full run is paid for.
- `fg compare` shows how many runs follow each rule the brief leaves open, and names runs that were told a rule and still break it.

### Changed

- `fg score`, `fg evidence` and `fg compare` refuse or leave out runs made with tests other than those in use, and name them.
- Scorecards have two new fields, `blocked` and `topics`. Reports of `fg compare` give the number of checks that could not be
  measured, not their names.

## [0.4.0] - 2026-12-28

### Breaking changes

- **Every model may use its provider's full reply length.** Pi 0.73.1 asked for at most 32,000 output tokens, whatever the model allows.
  The new Pi asks for the limit the pinned provider publishes. Claude Code is told the same, up to its own maximum
  of 128,000. A run or batch begun under another setup cannot be finished, and `fg compare` refuses to mix setups, so new runs
  cannot be compared with older ones. Rebuild the images with `uv run python -m fg images build`.
- **Pi 1.12.0 instead of 0.73.1,** from its new package `@earendil-works/pi-coding-agent`. Its system prompt is shorter and
  names the model, it no longer runs a command that was cut off halfway, and its costs are what OpenRouter billed, where
  OpenRouter says so.
- **Reply limits belong to a provider.** In `kit/eval/prices.yaml`, `max_tokens` can now be set per provider pin, and Claude Code
  combinations need it too.
- **An app that does not start now counts against the model.** A build that cannot start, or that asks for packages that do
  not exist, is `below gate`. An app broken by a change request scores zero for that change. Both used to leave the run
  `incomplete` and out of every mean, so a broken app cost less than a half-working one.
- **Verdicts use delivery.** `fg compare` leads with the mean over every fair attempt, builds below the gate included. Each pair
  gets a 95% margin from its own runs and comes out `different` or `inconclusive`, which replaces `tie`.
- **Unusable code scores zero, and a failed quality tool stops the run** instead of changing the score.
- **A new fault probe.** A restart check that fails only while a test is being prepared no longer earns credit. Runs measured
  with the old probe cannot be compared with new ones until you run `uv run python -m fg evidence runs` (free).
- **`fg compare` refuses runs scored in different images** and says how to measure them again. New runs record the scorer image.

### Added

- A model whose reply was cut off at the limit is asked to continue if its harness did not recover by itself: at most three
  times per session, nudges included, with no penalty and no extra time or money.
- `fg compare` shows the reply limits, cut-offs and overruns of each combination.
- `fg compare` names the image of each measurement that differs and the free command that repeats it. It no longer skips a
  finished run without a card, and `fg batch list` shows a batch with an unfinished replay as "needs scoring".
- `fg doctor` and `fg run` stop when a provider publishes another reply limit than the one we ask for.

### Fixed

- Pi may repeat a failed request after it reported the error. The kit stopped listening at the error and recorded a crash. It now
  waits until Pi is finished.
- What Pi spends on summarizing a long conversation now counts towards the session's cost.
- The credit check includes what OpenRouter holds back for one reply of full length: it refuses requests without that much credit.
- Claude Code reports an error once its own three recoveries from a cut-off are spent. That, or a full context, no longer
  counts as a crash.
- A project that cannot load once its saved data is deleted no longer leaves its run without a score.
- Every file Python can load is measured, and a project's own tool settings no longer affect its score.
- Hanging apps, slow mutations, dependency conflicts with the scorer's tools, provider lookups that time out and unrelated restart
  failures no longer distort a score.
- Hidden tests that an app never answers count as failures after a second try. They used to end the run without its change requests.
- A test process that crashes twice on a mutation (out of memory, for example) no longer counts as catching it. If that
  happens on more than 5% of the mutations, the run is `incomplete`.
- If the simulated user's answer cannot be read twice, the step ends as crashed. It used to be taken as "no questions".
- Code with a syntax error gets the worst type-checking score instead of none.
- When it is unclear why a project cannot be installed, the run stops and can be resumed.

### Changed

- Claude Code combos, `claude-opus` included, name `reasoning_effort: high` instead of relying on the default.
- `fg calibrate` also checks a broken app and a restart check in test setup.

## [0.3.0] - 2026-12-26

### Breaking changes

- **New runs cannot be compared with runs from 0.2.0.** The task now names exact package versions (task version 2).
  `fg compare` refuses a folder that holds both; choose one with `--task 1` or `--task 2`.
- **Saved runs can get different scores.** Tests that restart storage or a server process now earn credit, mutation
  results are repeatable, and scoring runs on the same operating system as the models. To compare saved runs with each
  other, remeasure all of them (see "Upgrading").
- **Runs can now end as `invalid` or `incomplete` instead of getting a low score**, for example when the wrong provider
  answered, or when a project's own tests fail in the scorer. A person can settle a case in the run's `review.yaml`.
- **`fg run` stops with exit code 3** after a crash, a wrong provider or a scorer fault. Run the same command again to resume.
- **`scripts/run_open_evals.sh` starts a new batch every time.** It used to top up existing runs. It now shows the cost and asks
  first, so unattended use needs `--yes`. `--resume` finishes a batch. Reports go to `runs/batch-<name>.md`.
- **A project's own code can no longer read `/kit`** or the run folder while it is scored.
- A `reasoning_effort` that the harness does not support is now a configuration error.

### Added

- `reasoning_effort` now reaches Claude Code and Pi, with three new `pi-*-high` combos.
- Named batches: `fg batch list`, and `--batch` and `--by-batch` in `fg compare`.
- `fg calibrate` checks the scorer against projects with known results. It is free.
- `fg compare` shows 95% margins and calls ties.
- Checks of the provider, reasoning level and OpenRouter credit before a run starts paying.
- Packages missing from the scoring image are downloaded once, from PyPI only.
- `fg --version`, and `kit_version` in each new run's `meta.yaml`.

### Fixed

- **Security:** a submitted project could overwrite its own scoring records and read the hidden tests and answers. It now runs as a
  separate user that can reach neither.
- A scorer fault no longer skips a run's change requests. `--resume` repeats missing scoring without paying for the model again.
- Pausing a run no longer uses up its time budget. Reported minutes now leave out the simulated user.
- Rescoring the build measures the build, not the code after the change requests.
- Old time zone names such as `EST5EDT` work in the scorer.

### Known limits

- The injected-fault checks run inside a project's own test process, so tests written to deceive them still could.
- A test process that crashes or runs out of memory counts as a caught mutation.
- `fg compare` does not check that runs were scored with the same image.

### Upgrading

1. Finish or set aside unfinished runs before upgrading.
2. Run `uv sync --locked`, then `uv run python -m fg images build`. The scoring images have changed.
3. To keep comparing your saved runs with each other, remeasure all of them. This calls no models:

   ```bash
   for r in runs/*/[0-9]*; do
     uv run python -m fg run-step "$r" score-build --force && uv run python -m fg run-step "$r" score --force
   done
   uv run python -m fg evidence runs
   uv run python -m fg evidence runs --acceptance
   ```

4. To compare models on the new task, start new runs for each one.

## [0.2.0] - 2026-12-24

The first tagged version, added afterwards to mark the state before 0.3.0. It covers all earlier work: running Claude
Code, Pi and Codex directly in Podman, the 100-point scoring, configurable model backends, the bundled evaluator, and provider
pins for Claude Code's open models and Codex.

[0.6.0]: https://github.com/mpg-technologies/frontier-gap/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/mpg-technologies/frontier-gap/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/mpg-technologies/frontier-gap/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/mpg-technologies/frontier-gap/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/mpg-technologies/frontier-gap/tree/v0.2.0
