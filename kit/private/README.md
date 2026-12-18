# Frontier Gap evaluator kit

These are the scorer-side fixtures for Frontier Gap. This directory is included in a regular checkout.
The automated runner gives the agent a separate workspace and uses these fixtures on the evaluator side.

```
hidden_tests/                 black-box pytest suite (base, ambiguity:A1-A5, cr:CR1-CR5 tags)
task/answers.md               the simulated user's answer sheet
task/changes/CR1-5.md         the change requests given to the maintainer
reference/                    reference implementation, switched to each CR stage by FG_CRS
mutants/                      broken copies of the reference; every one must fail a hidden test
scoring/reference-quality.json  the reference's static-quality numbers
effectiveness/                scored fault probes and worker for the v2 test evidence
docs/                         full designs and implementation plans
```

The import starts from the pinned kit snapshot `43679ac56e7362933bc20cad73d211940174c37a`.

[Maintenance coverage, severity and fault inventory](docs/maintenance-coverage.md)
