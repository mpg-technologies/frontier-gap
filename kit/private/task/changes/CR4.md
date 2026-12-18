# Change request CR4: standard error format

The screens team wants errors in the standard **RFC 7807** "problem details" format.

Every error response now has the header `Content-Type: application/problem+json` and this body:

```json
{"type": "https://frontier-gap.dev/errors/over_capacity",
 "title": "Over capacity",
 "status": 422,
 "detail": "8 attendees but the room seats 6",
 "code": "over_capacity"}
```

- `code` is the error code from the contract; `type` is `https://frontier-gap.dev/errors/<code>`.
- `status` equals the HTTP status; `title` is a short human-readable summary; `detail` explains this case.
- A `conflict` response keeps its `conflicts` list as an extra member of the same object.
- Status codes and error codes do not change.
