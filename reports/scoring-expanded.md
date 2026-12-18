# Frontier Gap scoring comparison (expanded)

Original scores use the saved original tests. The expanded profile uses 45 replayed maintenance tests and measured
fault detection on frozen submissions. Both scoring and acceptance coverage changed.

Means use paired scores only. Delivery counts below-gate builds as zero and excludes incomplete
measurements. Higher scores under a new formula do not indicate improved implementations.

| Combination | Paired / attempts | Below gate | Incomplete | Original | Score | Change | Delivery |
|---|---:|---:|---:|---:|---:|---:|---:|
| claude-opus | 3/3 | 0 | 0 | 83.97 | 92.63 | +8.67 | 92.63 |
| pi-deepseek | 3/3 | 0 | 0 | 81.57 | 87.33 | +5.77 | 87.33 |
| pi-deepseek-1214 | 3/3 | 0 | 0 | 80.37 | 86.30 | +5.93 | 86.30 |
| pi-inkling-small | 2/3 | 1 | 0 | 75.65 | 85.00 | +9.35 | 56.67 |
| pi-qwen4-35b | 1/1 | 0 | 0 | 60.70 | 79.50 | +18.80 | 79.50 |
| pi-qwen4-35b-morph | 3/3 | 0 | 0 | 78.90 | 87.53 | +8.63 | 87.53 |

## Measured test effectiveness

Mean points earned from API fault probes. A test must observe the injected behavior and
fail where its control passed. Direct storage checks and external servers can escape detection.

| Combination | Build / 4 | Changes / 5 | Regression / 2 | Total / 11 |
|---|---:|---:|---:|---:|
| claude-opus | 4.00 | 5.00 | 2.00 | 11.00 |
| pi-deepseek | 4.00 | 4.83 | 1.95 | 10.79 |
| pi-deepseek-1214 | 4.00 | 5.00 | 2.00 | 11.00 |
| pi-inkling-small | 3.67 | 4.00 | 1.64 | 9.31 |
| pi-qwen4-35b | 4.00 | 4.00 | 2.00 | 10.00 |
| pi-qwen4-35b-morph | 4.00 | 5.00 | 2.00 | 11.00 |

## Mean area scores

| Combination | Correctness | Requirements | Maintenance | Static | Design | Code | Tests |
|---|---:|---:|---:|---:|---:|---:|---:|
| claude-opus | 100.0 | 86.7 | 96.7 | 88.1 | 88.2 | 76.5 | 96.2 |
| pi-deepseek | 100.0 | 66.7 | 95.6 | 70.8 | 84.0 | 69.3 | 93.5 |
| pi-deepseek-1214 | 100.0 | 66.7 | 95.7 | 66.7 | 81.2 | 69.3 | 92.0 |
| pi-inkling-small | 99.3 | 70.0 | 94.1 | 71.4 | 82.3 | 64.8 | 79.6 |
| pi-qwen4-35b | 97.2 | 80.0 | 86.6 | 67.1 | 77.1 | 62.5 | 60.0 |
| pi-qwen4-35b-morph | 99.5 | 78.3 | 96.9 | 65.3 | 82.6 | 70.8 | 94.9 |

## Individual attempts

| Combination | Run | Status | Original | Score | Change |
|---|---:|---|---:|---:|---:|
| claude-opus | 1 | scored | 85.4 | 92.9 | +7.5 |
| claude-opus | 2 | scored | 85.8 | 93.0 | +7.2 |
| claude-opus | 3 | scored | 80.7 | 92.0 | +11.3 |
| pi-deepseek | 1 | scored | 80.1 | 86.6 | +6.5 |
| pi-deepseek | 2 | scored | 83.6 | 88.2 | +4.6 |
| pi-deepseek | 3 | scored | 81.0 | 87.2 | +6.2 |
| pi-deepseek-1214 | 1 | scored | 78.5 | 86.2 | +7.7 |
| pi-deepseek-1214 | 2 | scored | 80.6 | 86.0 | +5.4 |
| pi-deepseek-1214 | 3 | scored | 82.0 | 86.7 | +4.7 |
| pi-inkling-small | 1 | scored | 71.2 | 84.4 | +13.2 |
| pi-inkling-small | 2 | below gate | — | — | — |
| pi-inkling-small | 3 | scored | 80.1 | 85.6 | +5.5 |
| pi-qwen4-35b | 1 | scored | 60.7 | 79.5 | +18.8 |
| pi-qwen4-35b-morph | 1 | scored | 81.2 | 87.1 | +5.9 |
| pi-qwen4-35b-morph | 2 | scored | 76.5 | 87.6 | +11.1 |
| pi-qwen4-35b-morph | 3 | scored | 79.0 | 87.9 | +8.9 |
