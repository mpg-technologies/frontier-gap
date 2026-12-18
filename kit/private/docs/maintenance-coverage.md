# Maintenance acceptance coverage

The 45 maintenance cases run cumulatively on top of the 72 base and 10 ambiguity checks.
Each row names representative cases in hidden_tests/test_crN.py. Severity describes the impact
of the defect. Scoring still uses equal shares within each change request.

| Requirement | Nominal and boundary cases | Negative or interaction checks | Severity | Reference mutants |
|---|---|---|---|---|
| CR1 revised slots | Ten minutes, 180 minutes, fractional offset recurring series | 9/181 minutes and invalid step precedence, string duration, obsolete step | High | old_maximum_kept, coerces_string_duration |
| CR2 restart durability | Recover bookings and cancelled occurrences, retain identifiers | Delete room, cancel and rebook series, recover conflicts, reset, repeat three restart cycles | Critical | cancellations_not_persisted, room_removal_lost |
| CR3 monthly recurrence | Second and last weekday, year rollover, inclusive leap day | Bad types, invalid weekdays, conflict, half-hour DST, cancellation then restart | High | last_week_off_by_one, boolean_week |
| CR4 problem details | Check type, detail, title, status, code and media type | Malformed JSON, invalid monthly fields, ordered multi-date conflicts | Medium | wrong_content_type, bad_monthly_problem |
| CR5 atomic groups | Multiple time zones, singleton and repeated groups, persisted 800 occurrences | Overlapping writers, invalid rooms in both orders, rollback, monthly cancellation, multiple sorted conflicts | Critical | conflicts_first_room_only, single_room_missing_id |

## Section 9 audit

- Concurrency covers competing groups with a shared room over four synchronized rounds and the base single-slot race. Concurrent cancellations and arbitrary operation interleavings remain open.
- Persistence covers repeated restarts, deleted data and conflict indexes. No simulated process crash during commit or corrupted database.
- Validation combines bad fields and type mismatches. No exhaustive schema fuzzing.
- Time handling covers Kathmandu and Lord Howe in addition to the base DST zones.
- Multi-resource and recurrence cases exercise rollback, ordering and conflicts, across maintenance stages.
- Scale covers an eight-room, 100-day round trip including a restart. No sustained throughput or latency benchmark.
- Reliability covers bounded repeated restart and concurrency scenarios. A single successful run cannot rule out flaky behavior.

## Test effectiveness

The fault inventory in effectiveness/probes.py is distinct from the reference mutants. Six
shared response faults run at build. Two new faults run per change. At CR5 the final suite
also faces the 14 earlier faults. Check errors, calls, unexercised and survived results in the
private run artifacts before interpreting any small score differences. Reopen probes observe
a new FastAPI instance in the same test. Store-only and separate-process checks are outside
this HTTP instrumentation. A detected response fault does not prove the corresponding internal
state transition is correct. The separate hidden suite verifies actual service behavior.
