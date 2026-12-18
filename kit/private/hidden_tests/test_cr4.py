from helpers import assert_error, book, book_ok, client, make_room, needs

pytestmark = needs("CR4")


def _problem(resp, status, code):
    data = assert_error(resp, status, code)
    assert data["type"] == f"https://frontier-gap.dev/errors/{code}"
    assert isinstance(data["title"], str) and data["title"]
    assert isinstance(data["detail"], str) and data["detail"]
    return data


def test_cr4_not_found_is_problem_json():
    _problem(client.get("/rooms/nope"), 404, "not_found")


def test_cr4_validation_error_is_problem_json():
    _problem(book(make_room(capacity=2), "2027-02-01T09:00", attendees=3), 422, "over_capacity")


def test_cr4_malformed_request_is_problem_json():
    _problem(client.post("/rooms", json={"capacity": 2}), 422, "invalid_request")


def test_cr4_conflict_keeps_conflicts_member():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00")
    data = _problem(book(room, "2027-02-01T09:00"), 409, "conflict")
    assert data["conflicts"] == [{"date": "2027-02-01", "booking_id": b1["id"]}]


def test_cr4_invalid_json_body():
    _problem(client.post("/bookings", content=b"{", headers={"Content-Type": "application/json"}),
             422, "invalid_request")


def test_cr4_multiple_conflicts_in_date_order():
    room = make_room()
    rep = {"freq": "daily", "until": "2027-02-03"}
    b = book_ok(room, "2027-02-01T09:00", repeat=rep)
    data = _problem(book(room, "2027-02-01T09:10", 10, repeat=rep), 409, "conflict")
    assert data["conflicts"] == [{"date": f"2027-02-0{i}", "booking_id": b["id"]} for i in range(1, 4)]


def test_cr4_monthly_validation_details():
    rep = {"freq": "monthly", "week": 0, "weekday": "MON", "until": "2027-03-01"}
    _problem(book(make_room(), "2027-02-01T09:00", repeat=rep), 422, "invalid_repeat")
