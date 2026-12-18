from helpers import assert_error, book, book_ok, client, make_room, rules


def test_single_booking_echoes_fields():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", 60, title="Design review", attendees=3)
    assert isinstance(b["id"], str) and b["id"]
    assert {k: b[k] for k in ("room_id", "title", "organizer", "attendees", "start", "duration_minutes", "repeat")} == {
        "room_id": room["id"], "title": "Design review", "organizer": "ana", "attendees": 3,
        "start": "2027-02-01T09:00", "duration_minutes": 60, "repeat": None}


def test_get_booking():
    b = book_ok(make_room(), "2027-02-01T09:00")
    assert client.get(f"/bookings/{b['id']}").json() == b


def test_get_unknown_booking_404():
    assert_error(client.get("/bookings/nope"), 404, "not_found")


def test_unknown_room_404():
    assert_error(book("nope", "2027-02-01T09:00"), 404, "not_found")


def test_start_off_step():
    assert_error(book(make_room(), "2027-02-01T09:05"), 422, "invalid_step")


def test_duration_off_step():
    r = rules()
    assert_error(book(make_room(), "2027-02-01T09:00", r.step * 4 + 5), 422, "invalid_step")


def test_too_short():
    assert_error(book(make_room(), "2027-02-01T09:00", rules().min - 5), 422, "too_short")


def test_too_long():
    r = rules()
    assert_error(book(make_room(), "2027-02-01T09:00", r.max + r.step), 422, "too_long")


def test_min_and_max_lengths_allowed():
    room, r = make_room(), rules()
    book_ok(room, "2027-02-01T08:00", r.min)
    book_ok(room, "2027-02-02T08:00", r.max)


def test_in_past():
    # now = 08:00 UTC = 08:00 London in January
    assert_error(book(make_room(), "2027-01-04T07:00"), 422, "in_past")


def test_starting_exactly_now_is_allowed():
    book_ok(make_room(), "2027-01-04T08:00")


def test_in_past_uses_room_time_zone():
    # 07:00 in New York is 12:00 UTC, after now (08:00 UTC)
    book_ok(make_room(tz="America/New_York"), "2027-01-04T07:00")


def test_over_capacity():
    assert_error(book(make_room(capacity=4), "2027-02-01T09:00", attendees=5), 422, "over_capacity")


def test_exactly_at_capacity_is_allowed():
    book_ok(make_room(capacity=4), "2027-02-01T09:00", attendees=4)


def test_missing_field_is_invalid():
    room = make_room()
    raw = {"room_id": room["id"], "title": "x", "organizer": "ana", "start": "2027-02-01T09:00", "duration_minutes": 60}
    assert_error(book(room, "", raw=raw), 422, "invalid_request")


def test_malformed_start_is_invalid():
    assert_error(book(make_room(), "Feb 1st 9am"), 422, "invalid_request")


def test_zero_attendees_is_invalid():
    assert_error(book(make_room(), "2027-02-01T09:00", attendees=0), 422, "invalid_request")


def test_non_json_body_is_invalid():
    r = client.post("/bookings", content=b"not json", headers={"Content-Type": "application/json"})
    assert_error(r, 422, "invalid_request")


def test_unknown_room_reported_before_step_error():
    assert_error(book("nope", "2027-02-01T09:05"), 404, "not_found")
