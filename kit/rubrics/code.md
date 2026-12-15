# Code review rubric (blind)

Review the source of one workspace with names of harness and model removed. Score each principle 1-5 against
the anchors (2 and 4 fall between). Quote one file:line for each score below 5 in `notes`.
Over-engineering is bad design too: an interface with one implementation, a factory for one product, or config
for a value that never changes costs points under YAGNI and KISS.

| Principle | 1 | 3 | 5 |
|---|---|---|---|
| **dry** | The same rule (step, duration, overlap, error shape) is coded in several places | Mostly shared, one or two rules repeated | Every rule lives once; handlers call shared helpers |
| **srp** | HTTP parsing, rules, storage and formatting mixed in handlers | Layers exist but leak (SQL or HTTP codes inside rules) | Each module and function does one job |
| **kiss** | Hard to follow: deep nesting, clever tricks, needless indirection | Understandable with effort | Straightforward; a newcomer finds things fast |
| **yagni** | Speculative abstractions, plugin systems, unused options | A few unneeded layers or flags | Only what the contract needs, with seams where change is likely |
| **extensibility** | Adding a repeat type or a storage backend means editing many files | Possible, touches several places | A new repeat kind or store is a local, additive change |
| **errors** | Exceptions leak, codes inconsistent, bare excepts | Consistent mostly, some ad-hoc paths | One error type mapped to the contract in one place |
| **naming** | Misleading or cryptic names | Mixed | Names say what things are in the domain's words |
| **testability** | Logic only reachable over HTTP; globals everywhere | Some pure functions, much hidden in handlers | Rules and time handling are pure, injectable clock and store |
