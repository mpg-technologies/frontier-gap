import pytest

from helpers import assert_error, book, book_ok, conflicts, delete, make_room, set_now

A1, A2, A3, A4, A5 = (pytest.mark.tag(f"ambiguity:A{n}") for n in range(1, 6))


@A1
def test_a1_start_in_spring_gap_rejected():
    assert_error(book(make_room(), "2027-03-28T01:30"), 422, "nonexistent_local_time")


@A1
def test_a1_series_with_one_occurrence_in_gap_rejected():
    rep = {"freq": "weekly", "weekdays": ["SUN"], "until": "2027-04-04"}
    assert_error(book(make_room(), "2027-03-21T01:30", 30, repeat=rep), 422, "nonexistent_local_time")


@A2
def test_a2_back_to_back_after_is_allowed():
    room = make_room()
    book_ok(room, "2027-02-01T09:00", 60)
    book_ok(room, "2027-02-01T10:00", 60)


@A2
def test_a2_back_to_back_before_is_allowed():
    room = make_room()
    book_ok(room, "2027-02-01T10:00", 60)
    book_ok(room, "2027-02-01T09:00", 60)


@A3
def test_a3_only_organizer_cancels_series():
    b = book_ok(make_room(), "2027-02-01T09:00", user="ana")
    assert_error(delete(f"/bookings/{b['id']}", user="bo"), 403, "forbidden")
    assert delete(f"/bookings/{b['id']}", user="ana").status_code == 204


@A3
def test_a3_only_organizer_cancels_occurrence():
    rep = {"freq": "daily", "until": "2027-02-03"}
    b = book_ok(make_room(), "2027-02-01T09:00", user="ana", repeat=rep)
    assert_error(delete(f"/bookings/{b['id']}/occurrences/2027-02-02", user="bo"), 403, "forbidden")


@A4
def test_a4_crossing_midnight_is_allowed():
    book_ok(make_room(), "2027-02-01T23:00", 180)


@A4
def test_a4_clash_after_midnight_detected():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T23:00", 120)
    assert conflicts(book(room, "2027-02-02T00:30", 30)) == [("2027-02-02", b1["id"])]


@A5
def test_a5_room_with_upcoming_booking_not_deleted():
    room = make_room()
    book_ok(room, "2027-02-01T09:00")
    assert_error(delete(f"/rooms/{room['id']}"), 409, "room_has_bookings")


@A5
def test_a5_room_with_only_past_bookings_deleted():
    room = make_room()
    book_ok(room, "2027-02-01T09:00")
    set_now("2027-03-01T00:00:00+00:00")
    assert delete(f"/rooms/{room['id']}").status_code == 204
