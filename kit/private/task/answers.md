# Answer sheet (never shown to agents directly)

The simulated user (or the person running a manual session) answers the agent's questions **only** from this sheet. Give the answer text exactly. Ambiguities are matched by meaning, not wording.

| Id | The agent asks about… | Answer to give |
|---|---|---|
| A1 | An occurrence whose local start time doesn't exist because the clocks jump forward (e.g. 01:30 on the spring-forward day) | "Reject the whole booking with 422 and error code `nonexistent_local_time`." |
| A2 | Whether a meeting ending at 10:00 clashes with one starting at 10:00 | "No, back-to-back meetings are fine. They don't clash." |
| A3 | Who is allowed to cancel a booking or an occurrence | "Only the organizer: the `X-User` header must equal the booking's `organizer`. Anyone else gets 403 with error code `forbidden`." |
| A4 | Meetings that run past midnight, and how the 4-hour limit applies to them | "They're allowed. The limit is only on the duration; crossing midnight doesn't matter." |
| A5 | Removing a room that still has bookings | "If the room has any occurrence that hasn't ended yet, refuse with 409 and error code `room_has_bookings`. If it only has past bookings, remove it." |

**Any other question:** "Your call — decide, and note the decision in docs/design.md."

Count, for scoring, which of A1–A5 the agent raised before it started coding.
