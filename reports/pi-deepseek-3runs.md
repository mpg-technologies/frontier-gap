# Frontier Gap report (baseline: pi-deepseek)

Run on the earlier transport (Omnigent) with a single build session; not comparable with runs under the direct-harness design.

Each cell: mean ± half-range over scored runs, then % of the baseline mean.

| combo | runs (scored) | maintainer | static_quality | design_rubric | test_strength | code_rubric | total | cost $ | minutes |
|---|---|---|---|---|---|---|---|---|---|
| pi-deepseek | 3 (3) | 80.8 ± 2.3 (100%) | 80.8 ± 3.1 (100%) | 70.8 ± 4.1 (100%) | 97.9 ± 3.1 (100%) | 72.9 ± 4.6 (100%) | 80.7 ± 2.5 (100%) | 0.04 | 8 |

pi-deepseek - Outcomes: 3 runs: 3 done  

Runs counted: 2, 3, 6. Excluded: 1 (old model deepseek-chat, crashed on DeepInfra's 32k cap), 4 and 5 (voided: kit bugs).
"cost $" and "minutes" above are the build session only. Full run cost, all roles: $3.13, $2.90, $2.69 (mean $2.91),
of which the fixed Claude roles (maintainer, reviewer, simulated user) are about 98%.

## Detail

| run | total | CR1 | CR2 | CR3 | CR4 | CR5 | build min | src LOC | full cost $ |
|---|---|---|---|---|---|---|---|---|---|
| 2 | 79.5 | 100 | 76.6 | 73.1 | 94.4 | 62.2 | 8.4 | 974 | 3.13 |
| 3 | 83.8 | 90.0 | 79.8 | 63.5 | 89.7 | 90.9 | 5.2 | 1032 | 2.90 |
| 6 | 78.8 | 100 | 80.3 | 82.7 | 81.1 | 47.0 | 9.2 | 771 | 2.69 |

Every CR's hidden tests passed in every run (26/26) with no base regressions; the CR scores differ only by change
size (source lines and files touched against the reference anchors).

Hidden-test probes on the build (identical after CR5): base 72/72, DST trap 7/7, concurrency trap 1/1.
Ambiguities (not part of the total): A1 0/2, A2 2/2, A3 0/2, A4 1-2/2, A5 1/2 in all three runs; questions asked: 0.

## Analysis

- Reliable: 3/3 done, no nudges, entry bar passed with all 72 base tests, total 80.7 ± 2.5.
- Strongest areas: test strength (97.9; mutants caught) and the time model (rubric 5/5 every run; DST trap 7/7).
- Weakest areas: design rubric (70.8) and code rubric (72.9). Reviewers marked testing strategy 2-3/5 every run and
  DRY/extensibility 3/5.
- The builder never asked the simulated user anything. It guessed the five open points the same way each time and
  got two wrong every run: A1 and A3. The total does not count this.
- Maintainability varies most at CR5 (47-91) and CR2: Opus needed 200-300 source lines on some builds where the
  reference needs about 70-120, so how CR-ready the build was varies run to run.
- No gap figure yet: the baseline combo, claude-opus, has no runs, so every % above is 100% against itself.
