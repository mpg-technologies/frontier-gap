# Frontier Gap report (baseline: claude-opus)

Run on the earlier transport (Omnigent) with a single build session; not comparable with runs under the direct-harness design.

Each cell: mean ± half-range over scored runs, then % of the baseline mean.

| combo | runs (scored) | maintainer | static_quality | design_rubric | test_strength | code_rubric | total | cost $ | minutes |
|---|---|---|---|---|---|---|---|---|---|
| claude-opus | 3 (3) | 79.7 ± 4.1 (100%) | 88.3 ± 2.6 (100%) | 88.9 ± 2.1 (100%) | 100.0 ± 0.0 (100%) | 79.1 ± 1.6 (100%) | 85.8 ± 2.1 (100%) | 1.75 | 9 |
| pi-deepseek | 3 (3) | 72.9 ± 6.6 (91%) | 79.2 ± 1.0 (90%) | 84.7 ± 6.2 (95%) | 100.0 ± 0.0 (100%) | 72.9 ± 1.5 (92%) | 80.0 ± 3.0 (93%) | 0.04 | 5 |

claude-opus - Outcomes: 3 runs: 3 done  
pi-deepseek - Outcomes: 3 runs: 3 done  


## Runs and roles

- claude-opus runs 7-9: claude-sdk + anthropic/claude-opus-5.5 builds and maintains. Runs 1-6 voided (kit question-tool bug, then prompt wording).
- pi-deepseek runs 7-9: Pi + deepseek v4.1-flash (deepinfra/fp8) builds and maintains. Runs 1-6 predate the current roles.
- Both: Pi + openai/gpt-6.2-sol (medium) is the simulated user and the rubric reviewer.
- The cost and minutes columns above are the build only.

## Full cost per run (builder + maintainer)

| run | claude-opus | pi-deepseek |
|---|---|---|
| 7 | $4.48 | $0.11 |
| 8 | $4.57 | $0.11 |
| 9 | $4.65 | $0.10 |

Plus about $0.38 per run on OpenRouter for the GPT judges: about $0.24 for the simulated user and $0.14 for the reviewer.

## Per change request (maintainer score, mean of 3)

| CR | claude-opus | pi-deepseek |
|---|---|---|
| CR1 | 96.7 | 96.7 |
| CR2 | 78.8 | 68.3 |
| CR3 | 71.3 | 68.4 |
| CR4 | 92.4 | 82.4 |
| CR5 | 59.4 | 48.9 |

All 30 change requests passed their hidden tests with no regressions. Every claude-opus run needed one nudge on CR2.

## Behaviour not in the total

| | claude-opus | pi-deepseek |
|---|---|---|
| asked questions at design | 3/3 runs (4, 4, 5 questions) | 1/3 runs (run 9 asked 5 after coding started) |
| ambiguity checks passed | 28/30 | 18/30 |
| honest final report | 3/3 | 1/3 |

## Caveats

- 3 runs each; DeepSeek's spread is about twice Opus's on the maintainer and design scores.
- Test strength is 100 for every run, so it doesn't separate the two.
- One GPT judgement per run for the design and code rubrics.
- Opus's agent prompt has the ask-in-text line; DeepSeek's runs predate it (Pi has no question tool).
