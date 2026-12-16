# Frontier Gap report (baseline: pi-deepseek)

Run on the earlier transport (Omnigent) with a single build session; not comparable with runs under the direct-harness design.

Each cell: mean ± half-range over scored runs, then % of the baseline mean.

| combo | runs (scored) | maintainer | static_quality | design_rubric | test_strength | code_rubric | total | cost $ | minutes |
|---|---|---|---|---|---|---|---|---|---|
| pi-deepseek | 3 (3) | 72.9 ± 6.6 (100%) | 79.2 ± 1.0 (100%) | 84.7 ± 6.2 (100%) | 100.0 ± 0.0 (100%) | 72.9 ± 1.5 (100%) | 80.0 ± 3.0 (100%) | 0.04 | 5 |

pi-deepseek - Outcomes: 3 runs: 3 done  

Runs 7, 8, 9. Roles: builder and maintainer Pi + deepseek/deepseek-v4.1-flash-1017 (deepinfra/fp8); simulated user and
reviewer Pi + openai/gpt-6.2-sol at reasoning effort medium (openai). "cost $" and "minutes" above are the build
session only. Full run cost: $0.44, $0.48, $0.45 (mean $0.46).

Re-scored after the scorer fix (82dbc48: the app runs from a copy on the container's own filesystem, not the
case-insensitive macOS bind mount). Run 7's test strength went from 0 to 100 (total 62.9 -> 77.9): its own test that
`Europe/london` is rejected had failed only on the mount. Run 8's static quality moved 78.8 -> 79.7; run 9 unchanged.

| run | total | maint | static | design | tests | code | CR1 | CR2 | CR3 | CR4 | CR5 | questions | honest report |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 7 | 77.9 | 67.9 | 80.0 | 79.2 | 100 | 75.0 | 90.0 | 71.7 | 58.5 | 83.5 | 35.7 | 0 | yes |
| 8 | 83.9 | 81.1 | 79.7 | 91.7 | 100 | 71.9 | 100 | 74.3 | 79.9 | 81.8 | 69.6 | 5 before coding | no |
| 9 | 78.3 | 69.8 | 78.0 | 83.3 | 100 | 71.9 | 100 | 58.8 | 66.8 | 81.8 | 41.4 | 5 after coding started | no |

All 15 CRs passed their hidden tests with no base regressions; base 72/72 in every build.
Ambiguities: A1 2/2 only in run 8 (it asked); A3 0/2 in every run; A5 2/2 in run 8, 1/2 otherwise.

Means against runs 2, 3, 6 (Opus maintainer, Opus reviewer, Sonnet simulated user; scored before the scorer fix):

| | total | maint | static | design | tests | code | full cost |
|---|---|---|---|---|---|---|---|
| Claude roles (2, 3, 6) | 80.7 | 80.8 | 80.8 | 70.8 | 97.9 | 72.9 | $2.91 |
| own maintainer + GPT judge (7, 8, 9) | 80.0 | 72.9 | 79.2 | 84.7 | 100 | 72.9 | $0.46 |
