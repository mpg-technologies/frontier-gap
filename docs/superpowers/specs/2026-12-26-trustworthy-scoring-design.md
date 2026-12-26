# Trustworthy scoring: what must be true before PR 7 merges

Goal: score a model and harness combination so that combinations can be compared. A finding is an issue only if it breaks a
rule below. A finding that breaks none is noted, not fixed.

## Rules

**R1. Every finished attempt has exactly one outcome.**

| What happened | Outcome |
|---|---|
| Everything was measured | `scored` |
| The model's build fails the entry check, does not start, cannot be installed, or stops answering | `below gate`: delivers 0 |
| The model breaks its app or code later | `scored`, with zero for what no longer works |
| The scorer, network, a tool or an image failed, or the cause is unclear | the run stops and can be resumed; never a low score |
| A model step crashed, or the wrong provider answered | `invalid`, until a person decides |
| The app works but its own tests cannot run in the scorer | `incomplete`, until a person decides |

**R2. Breaking something never pays.** A broken app or file scores no higher than the same project before it broke, in every area.

**R3. Credit needs evidence.** A crash, a time-out on a slow machine, a test-setup failure or an unrelated failing test is never proof
that a test caught a fault.

**R4. The headline comparison counts every fair attempt.** Delivery (below gate = 0) carries the margins and verdicts. The
score of successful runs is shown beside it, without a verdict.

**R5. Statistics claim no more than the data shows.** Margins are Welch 95% intervals for each pair. The verdict is `different`
or `inconclusive`, never `tie`.

**R6. Compared runs were measured alike.** Every measurement records its image. Different images are refused, and unrecorded ones
are named in the report.

**R7. One report never contradicts itself.** Every table uses the same definition of a scored run.

**R8. Status is true.** `fg batch list`, resume and exit codes agree with what the comparison will say.

## Findings to resolve

| ID | Finding | Rule | Task |
|---|---|---|---|
| F1 | A combination that fails 3 of 5 runs is declared better, because verdicts ignore failures | R4 | 8 |
| F2 | A final app whose only source file has a syntax error, or has no source, drops out of the results | R1 | 2 |
| F3 | A slow test run counts as a caught mutation | R3 | 5 |
| F4 | A conflict with the scorer's own test tools is blamed on the app | R1 | 4 |
| F5 | A build that hangs drops out, because tests of later changes are counted | R1 | 3 |
| F6 | Image checks miss mixed evidence and acceptance images, per-stage images, and unrecorded ones | R6 | 7 |
| F7 | An unrelated failing test earns database restart credit | R3 | 6 |
| F8 | The summary and certainty tables disagree about the same run | R7 | 8 |
| F9 | Margins assume equal spread in all combinations; "tie" claims equality | R5 | 8 |
| F10 | A file with a syntax error still gets about 89/100 for static quality, because tools skip it | R2 | 2 |
| F11 | An app that hangs after a change drops out when its own tests hang too | R1 | 3 |
| F12 | Failed quality tools let paid steps continue, then the run has no score | R1, R8 | 2 |
| F13 | A rejected run keeps its batch failing | R8 | 9 |
| F14 | A failed or interrupted acceptance replay does not show in batch status | R8 | 9 |
| F15 | Forced rescoring of the build leaves the run half-finished | R8 | 7 |
| F16 | `fg calibrate` accepts an empty or partial probe result | R3 | 6 |
| F17 | The image behind the final static quality is not recorded | R6 | 7 |
| F18 | Invalid runs are counted under "Incomplete" | R7 | 8 |
| F19 | The reference app accepts unpadded dates and `week: 2.0` | none; asked for | 10 |

## Out of scope

- Making the evaluation harder. Nearly half the points barely separate the open models; that needs its own design.
- Fault probes run inside the project's own test process, so tests written to deceive them could.
- Paid runs. They need the user's yes first.
