from helpers import assert_error, book_ok, client, dates, delete, make_room, schedule

DAILY = {"freq": "daily", "until": "2027-02-03"}


def test_cancel_series():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    assert delete(f"/bookings/{b['id']}").status_code == 204
    assert schedule(room, "2027-01-01", "2027-03-01") == []
    assert_error(client.get(f"/bookings/{b['id']}"), 404, "not_found")


def test_cancel_one_occurrence():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    assert delete(f"/bookings/{b['id']}/occurrences/2027-02-02").status_code == 204
    assert dates(schedule(room, "2027-01-01", "2027-03-01")) == ["2027-02-01", "2027-02-03"]
    assert client.get(f"/bookings/{b['id']}").status_code == 200


def test_cancel_same_occurrence_twice_404():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    assert delete(f"/bookings/{b['id']}/occurrences/2027-02-02").status_code == 204
    assert_error(delete(f"/bookings/{b['id']}/occurrences/2027-02-02"), 404, "not_found")


def test_cancel_occurrence_not_in_series_404():
    b = book_ok(make_room(), "2027-02-01T09:00", repeat=DAILY)
    assert_error(delete(f"/bookings/{b['id']}/occurrences/2027-02-09"), 404, "not_found")


def test_cancel_unknown_booking_404():
    assert_error(delete("/bookings/nope"), 404, "not_found")
    assert_error(delete("/bookings/nope/occurrences/2027-02-01"), 404, "not_found")


def test_cancelled_occurrence_frees_the_slot():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    delete(f"/bookings/{b['id']}/occurrences/2027-02-02")
    book_ok(room, "2027-02-02T09:00")
