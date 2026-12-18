from helpers import moment, assert_error, book_ok, client, make_room, schedule


def test_range_is_half_open():
    room = make_room()
    for d in ("01", "02", "03"):
        book_ok(room, f"2027-02-{d}T09:00")
    assert [i["date"] for i in schedule(room, "2027-02-01", "2027-02-03")] == ["2027-02-01", "2027-02-02"]


def test_sorted_by_start():
    room = make_room()
    book_ok(room, "2027-02-01T14:00")
    book_ok(room, "2027-02-01T09:00")
    book_ok(room, "2027-01-31T16:00")
    assert [(i["date"], i["start_local"]) for i in schedule(room, "2027-01-01", "2027-03-01")] == [
        ("2027-01-31", "16:00"), ("2027-02-01", "09:00"), ("2027-02-01", "14:00")]


def test_item_fields():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", 90, title="Plan")
    (item,) = schedule(room, "2027-02-01", "2027-02-02")
    assert moment(item.pop("start")) == moment("2027-02-01T09:00:00+00:00")
    assert moment(item.pop("end")) == moment("2027-02-01T10:30:00+00:00")
    assert item == {"booking_id": b["id"], "title": "Plan", "date": "2027-02-01", "start_local": "09:00",
                    "end_local": "10:30"}


def test_other_rooms_absent():
    a, b = make_room("A"), make_room("B")
    book_ok(b, "2027-02-01T09:00")
    assert schedule(a, "2027-01-01", "2027-03-01") == []


def test_unknown_room_404():
    r = client.get("/rooms/nope/schedule", params={"from": "2027-01-01", "to": "2027-02-01"})
    assert_error(r, 404, "not_found")


def test_missing_from_is_invalid():
    room = make_room()
    assert_error(client.get(f"/rooms/{room['id']}/schedule", params={"to": "2027-02-01"}), 422, "invalid_request")


def test_to_not_after_from_is_invalid():
    room = make_room()
    r = client.get(f"/rooms/{room['id']}/schedule", params={"from": "2027-02-01", "to": "2027-02-01"})
    assert_error(r, 422, "invalid_request")
