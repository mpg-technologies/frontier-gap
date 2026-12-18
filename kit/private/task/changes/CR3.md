# Change request CR3: monthly meetings

Teams want meetings like "the second Tuesday of every month" or "the last Friday of the month".

Add a third `repeat` frequency:

```json
{"freq": "monthly", "week": 2, "weekday": "TUE", "until": "2027-12-31"}
```

- `week` is `1`, `2`, `3`, `4` (the nth such weekday of the month) or `-1` (the last one in the month).
- `weekday` is one of `MON TUE WED THU FRI SAT SUN`.
- There is one occurrence in each month, on that day, if it falls on or after the start date and on or before `until`.
- `weekdays` must be absent for monthly. Any other problem is `invalid_repeat`, as before.
- The response echoes the `repeat` object as sent.
- All existing rules (all-or-nothing, conflicts, local time) apply.
