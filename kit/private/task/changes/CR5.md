# Change request CR5: book several rooms at once

Cross-office meetings need a room in each office, booked together or not at all.

### `POST /bookings/group`

```json
{"room_ids": ["r1", "r4"], "title": "All-hands", "organizer": "ana", "attendees": 6,
 "start": "2027-05-03T16:00", "duration_minutes": 60, "repeat": null}
```

- `room_ids` is a non-empty list of distinct room ids. Every other field means the same as for `POST /bookings`, including `repeat` (optional).
- `start` is local time **in each room's own zone** (16:00 in London and 16:00 in New York).
- Every rule applies to every room. If anything fails for any room, **nothing** is stored.
- **201**: `{"bookings": [<booking>, …]}`, one ordinary booking per room, in `room_ids` order. Each can be read, cancelled and seen in schedules like any other booking.
- **409**: as for a single booking, but each conflict also names the room: `{"room_id": "r4", "date": "2027-05-03", "booking_id": "b9"}`, sorted by `room_id` order in the request, then `date`, then `booking_id`.
- Other errors are the same as for `POST /bookings`, reported for the first room (in `room_ids` order) that fails. A list that is empty or has duplicates is `invalid_request`.
