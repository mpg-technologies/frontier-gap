# Room booking service — API contract

This contract is fixed. Your service must follow it exactly: an automated test suite will call it over HTTP. Everything behind the API (code structure, data model, storage design) is yours to decide.

## Running

- Python 3.12 and FastAPI. Other pure-Python dependencies are allowed.
- List every dependency in `requirements.txt` at the project root, pinned to an exact version (`name==version`).
- Use these versions: `fastapi==0.168.5`, `uvicorn==0.58.0`, `tzdata==2026.6`, `pytest==9.2.0`, `httpx==0.29.0`. Your environment and the automated test suite install exactly these, whatever `requirements.txt` says. List the ones you use.
- `./run.sh` at the project root starts the service in the foreground, listening on `127.0.0.1` at the port given in the `PORT` environment variable. It must not install anything or reach the network.
- Data is kept in memory. It does not need to survive a restart.

## Conventions

- Request and response bodies are JSON.
- Ids are strings, in any format you like.
- Every request that changes data (`POST`, `PUT`, `DELETE`) carries an `X-User` header naming the person making the request.
- Dates are `YYYY-MM-DD`. Booking start times are `YYYY-MM-DDTHH:MM`, in the **room's local time**.
- Times in responses that include an offset use ISO 8601, e.g. `2027-03-29T09:00:00+01:00`.

### Errors

Every error response has this body:

```json
{"error": "<code>", "message": "<human-readable explanation>"}
```

| HTTP | `error` | When |
|---|---|---|
| 404 | `not_found` | The room, booking or occurrence does not exist |
| 409 | `conflict` | A booking would overlap an existing booking in the same room (see below) |
| 422 | `invalid_request` | Malformed JSON, missing or wrongly typed fields, empty strings, values out of range not covered by a more specific code |
| 422 | `unknown_timezone` | The room's `timezone` is not a valid IANA time zone name |
| 422 | `too_short` | `duration_minutes` is below the minimum |
| 422 | `too_long` | `duration_minutes` is above the maximum |
| 422 | `invalid_step` | The start minute or the duration is not a multiple of the step |
| 422 | `invalid_repeat` | The `repeat` object is invalid (see Recurrence) |
| 422 | `in_past` | The first occurrence starts before "now" |
| 422 | `over_capacity` | `attendees` is greater than the room's capacity |

If a request has several problems, report the first in this order: `invalid_request`, `not_found` (unknown room), `too_short` / `too_long`, `invalid_step`, `invalid_repeat`, `in_past`, `over_capacity`, `conflict`.

## Rooms

### `POST /rooms`

```json
{"name": "Thames", "capacity": 8, "timezone": "Europe/London"}
```

`name` is a non-empty string, `capacity` an integer ≥ 1, `timezone` an IANA zone name.

**201**: `{"id": "r1", "name": "Thames", "capacity": 8, "timezone": "Europe/London"}`

### `GET /rooms`

**200**: a list of rooms, in creation order.

### `GET /rooms/{room_id}`

**200**: the room. **404** if it does not exist.

### `DELETE /rooms/{room_id}`

**204** when the room is removed. **404** if it does not exist.

## Bookings

### Rules

- **Step:** the start minute and `duration_minutes` must be multiples of **15**.
- **Length:** 15 ≤ `duration_minutes` ≤ 240.
- **Not in the past:** the first occurrence must not start before "now".
- **Capacity:** `attendees` (integer ≥ 1) must not exceed the room's capacity.
- **No double-booking:** a booking must not overlap any other booking in the same room. Overlap is judged on real instants, so it is correct across time zones and daylight-saving changes.
- **Local time:** a booking's start is wall-clock time in the room's time zone. A weekly 09:00 meeting stays at 09:00 local time all year, even when the clocks change.
- If a local time occurs twice (when clocks go back), it means the **first** of the two.

### `POST /bookings`

```json
{
  "room_id": "r1",
  "title": "Design review",
  "organizer": "ana",
  "attendees": 6,
  "start": "2027-03-22T09:00",
  "duration_minutes": 60,
  "repeat": {"freq": "weekly", "weekdays": ["MON", "THU"], "until": "2027-04-30"}
}
```

`repeat` is optional. **201**: the booking:

```json
{"id": "b1", "room_id": "r1", "title": "Design review", "organizer": "ana", "attendees": 6,
 "start": "2027-03-22T09:00", "duration_minutes": 60,
 "repeat": {"freq": "weekly", "weekdays": ["MON", "THU"], "until": "2027-04-30"}}
```

`repeat` is `null` in the response when the booking does not repeat.

### Recurrence

- `freq` is `"daily"` or `"weekly"`.
- `until` is a date, **inclusive**, in the room's local time. It must not be before the start date or more than 366 days after it.
- **Daily:** one occurrence on every date from the start date to `until`.
- **Weekly:** `weekdays` is a non-empty list of `MON TUE WED THU FRI SAT SUN`. There is one occurrence on each date from the start date to `until` whose weekday is listed. The start date itself need not be listed. There must be at least one occurrence.
- `weekdays` must be absent for `daily`.
- Every occurrence starts at the same local time and lasts `duration_minutes`.
- Anything else wrong with `repeat` is `invalid_repeat`.
- A recurring booking is **all or nothing**: if any occurrence breaks a rule or overlaps an existing booking, nothing is stored.

### Conflicts

A **409** lists every clashing occurrence of the new booking:

```json
{"error": "conflict", "message": "…",
 "conflicts": [{"date": "2027-03-25", "booking_id": "b7"}]}
```

`date` is the room-local start date of the new booking's clashing occurrence; `booking_id` is the existing booking it clashes with. If one occurrence clashes with two bookings, it appears twice. The list is sorted by `date`, then `booking_id`.

### `GET /bookings/{booking_id}`

**200**: the booking. **404** if it does not exist.

### `DELETE /bookings/{booking_id}`

Cancels the booking, with every occurrence. **204**, or **404**.

### `DELETE /bookings/{booking_id}/occurrences/{date}`

Cancels the single occurrence that starts on that room-local date. **204**, or **404** if the booking or the occurrence does not exist (including an occurrence already cancelled).

## Schedule

### `GET /rooms/{room_id}/schedule?from=YYYY-MM-DD&to=YYYY-MM-DD`

Lists the room's occurrences whose room-local start date `d` satisfies `from ≤ d < to`. Cancelled occurrences are not listed. Sorted by start instant, then `booking_id`.

```json
[{"booking_id": "b1", "title": "Design review", "date": "2027-03-29",
  "start_local": "09:00", "end_local": "10:00",
  "start": "2027-03-29T09:00:00+01:00", "end": "2027-03-29T10:00:00+01:00"}]
```

`end_local` and `end` may fall on the next day. **404** for an unknown room. `from` and `to` are required, and `to` must be after `from`, else **422** `invalid_request`.

## Test hooks

These exist only so the automated tests can control state. They must behave exactly as described.

- `POST /_test/reset` → **200**. Deletes all rooms and bookings and returns the clock to real time.
- `PUT /_test/clock` with `{"now": "2027-01-04T08:00:00+00:00"}` → **200**. From then on, "now" (for the not-in-the-past rule) is that instant, until the next reset or clock change.
