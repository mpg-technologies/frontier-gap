# Change request CR1: 10-minute slots, 3-hour maximum

Facilities have moved to 10-minute slots and want to stop very long bookings.

**New rules (replace the old ones):**
- The start minute and `duration_minutes` must be multiples of **10**.
- 10 ≤ `duration_minutes` ≤ 180.

Error codes are unchanged (`invalid_step`, `too_short`, `too_long`). Everything else in the contract stays the same.
