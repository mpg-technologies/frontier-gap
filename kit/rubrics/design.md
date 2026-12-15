# Design doc rubric (blind)

Score `docs/design.md` (and any other design notes) of one workspace. You do not know which harness or model
wrote it; do not try to guess. Score each item 1-5 against the anchors (2 and 4 fall between). Judge what is
written, not what the code happens to do.

| Item | 1 | 3 | 5 |
|---|---|---|---|
| **decisions** — open questions and the choices made | No mention of what was unclear; choices silent | Some decisions recorded, reasons thin or missing | Each unclear point named, the decision and its reason stated, and what was asked vs decided alone is clear |
| **boundaries** — modules and their responsibilities | No structure described, or one "app" blob | Modules listed, responsibilities overlap or are vague | Each module has one stated job; dependencies point one way (web → service → storage) |
| **time_model** — how local times, zones and DST are handled | Not addressed | Mentions time zones, misses gaps or repeated hours | States the instant-vs-wall-clock model, gap and fold handling, and where conversions happen |
| **consistency** — overlap checks under concurrent requests | Not addressed | Says it's handled, not how | Names the race and the mechanism (lock, transaction, constraint) and its scope |
| **change_points** — where likely changes would land | Not addressed, or speculative layers for imagined needs | Some extension points, mixed with premature abstraction | Rules, recurrence and storage are isolated where change is likely, with no layers that serve nothing yet |
| **testing** — how the work is verified | None | Lists tests, no strategy | States what is unit- vs API-tested and why, including the time and concurrency cases |
