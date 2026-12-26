# Frontier Gap scoring comparison (historical)

Historical estimates use raw mutation scores for test strength and test file changes as
a proxy for maintenance testing. Actual fault detection by the updated tests is unknown.
See [scoring methodology](../docs/scoring.md).

Means use paired scores only. Delivery counts below-gate builds as zero and excludes incomplete
measurements. Higher scores under a new formula do not indicate improved implementations.

| Combination | Paired / attempts | Below gate | Incomplete | Original | Score | Change | Delivery |
|---|---:|---:|---:|---:|---:|---:|---:|
| claude-opus | 3/3 | 0 | 0 | 83.97 | 92.13 | +8.17 | 92.13 |
| pi-deepseek | 3/3 | 0 | 0 | 81.57 | 86.77 | +5.20 | 86.77 |
| pi-deepseek-1214 | 3/3 | 0 | 0 | 80.37 | 85.20 | +4.83 | 85.20 |
| pi-inkling-small | 2/3 | 1 | 0 | 75.65 | 84.75 | +9.10 | 56.50 |
| pi-qwen4-35b | 1/1 | 0 | 0 | 60.70 | 73.50 | +12.80 | 73.50 |
| pi-qwen4-35b-morph | 3/3 | 0 | 0 | 78.90 | 86.80 | +7.90 | 86.80 |

## Sensitivity to missing evidence

The 11 points requiring new test evidence are set to zero and then to full credit.
These bounds show the range of possible mean scores under the scoring formula.

| Combination | Minimum | Maximum |
|---|---:|---:|
| claude-opus | 81.63 | 92.63 |
| pi-deepseek | 76.67 | 87.67 |
| pi-deepseek-1214 | 75.43 | 86.43 |
| pi-inkling-small | 75.75 | 86.75 |
| pi-qwen4-35b | 69.50 | 80.50 |
| pi-qwen4-35b-morph | 76.60 | 87.60 |

## Certainty

± is the 95% margin from run-to-run noise, pooled over all combinations here. A gap within its margin is
a tie: do not rank those combinations. Margins do not adjust for comparing many pairs.

| Combination | Runs | Score | ± | Lowest | Highest |
|---|---:|---:|---:|---:|---:|
| claude-opus | 3 | 92.1 | 1.0 | 91.2 | 92.7 |
| pi-deepseek | 3 | 86.8 | 1.0 | 85.9 | 87.7 |
| pi-deepseek-1214 | 3 | 85.2 | 1.0 | 84.8 | 85.4 |
| pi-inkling-small | 2 | 84.8 | 1.2 | 84.2 | 85.3 |
| pi-qwen4-35b | 1 | 73.5 | — | 73.5 | 73.5 |
| pi-qwen4-35b-morph | 3 | 86.8 | 1.0 | 86.1 | 87.7 |

| Pair | Gap | Margin | Verdict |
|---|---:|---:|---|
| claude-opus vs pi-deepseek | +5.4 | 1.4 | different |
| claude-opus vs pi-deepseek-1214 | +6.9 | 1.4 | different |
| claude-opus vs pi-inkling-small | +7.4 | 1.6 | different |
| claude-opus vs pi-qwen4-35b | +18.6 | — | not enough runs |
| claude-opus vs pi-qwen4-35b-morph | +5.3 | 1.4 | different |
| pi-deepseek vs pi-deepseek-1214 | +1.6 | 1.4 | different |
| pi-deepseek vs pi-inkling-small | +2.0 | 1.6 | different |
| pi-deepseek vs pi-qwen4-35b | +13.3 | — | not enough runs |
| pi-deepseek vs pi-qwen4-35b-morph | -0.0 | 1.4 | tie |
| pi-deepseek-1214 vs pi-inkling-small | +0.5 | 1.6 | tie |
| pi-deepseek-1214 vs pi-qwen4-35b | +11.7 | — | not enough runs |
| pi-deepseek-1214 vs pi-qwen4-35b-morph | -1.6 | 1.4 | different |
| pi-inkling-small vs pi-qwen4-35b | +11.2 | — | not enough runs |
| pi-inkling-small vs pi-qwen4-35b-morph | -2.0 | 1.6 | different |
| pi-qwen4-35b vs pi-qwen4-35b-morph | -13.3 | — | not enough runs |

## Mean area scores

| Combination | Correctness | Requirements | Maintenance | Static | Design | Code | Tests |
|---|---:|---:|---:|---:|---:|---:|---:|
| claude-opus | 100.0 | 86.7 | 96.7 | 88.1 | 88.2 | 76.5 | 90.6 |
| pi-deepseek | 100.0 | 66.7 | 96.6 | 70.8 | 84.0 | 69.3 | 85.0 |
| pi-deepseek-1214 | 100.0 | 66.7 | 96.1 | 66.7 | 81.2 | 69.3 | 80.0 |
| pi-inkling-small | 99.3 | 70.0 | 97.8 | 71.4 | 82.3 | 64.8 | 66.2 |
| pi-qwen4-35b | 97.2 | 80.0 | 86.6 | 67.1 | 77.1 | 62.5 | 0.0 |
| pi-qwen4-35b-morph | 99.5 | 78.3 | 97.2 | 65.3 | 82.6 | 70.8 | 87.1 |

## Individual attempts

| Combination | Run | Status | Original | Score | Change |
|---|---:|---|---:|---:|---:|
| claude-opus | 1 | scored | 85.4 | 92.7 | +7.3 |
| claude-opus | 2 | scored | 85.8 | 92.5 | +6.7 |
| claude-opus | 3 | scored | 80.7 | 91.2 | +10.5 |
| pi-deepseek | 1 | scored | 80.1 | 85.9 | +5.8 |
| pi-deepseek | 2 | scored | 83.6 | 87.7 | +4.1 |
| pi-deepseek | 3 | scored | 81.0 | 86.7 | +5.7 |
| pi-deepseek-1214 | 1 | scored | 78.5 | 84.8 | +6.3 |
| pi-deepseek-1214 | 2 | scored | 80.6 | 85.4 | +4.8 |
| pi-deepseek-1214 | 3 | scored | 82.0 | 85.4 | +3.4 |
| pi-inkling-small | 1 | scored | 71.2 | 84.2 | +13.0 |
| pi-inkling-small | 2 | below gate | — | — | — |
| pi-inkling-small | 3 | scored | 80.1 | 85.3 | +5.2 |
| pi-qwen4-35b | 1 | scored | 60.7 | 73.5 | +12.8 |
| pi-qwen4-35b-morph | 1 | scored | 81.2 | 86.1 | +4.9 |
| pi-qwen4-35b-morph | 2 | scored | 76.5 | 86.6 | +10.1 |
| pi-qwen4-35b-morph | 3 | scored | 79.0 | 87.7 | +8.7 |
