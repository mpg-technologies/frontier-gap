import pytest

from helpers import assert_error, book, book_ok, make_room, needs

pytestmark = needs("CR1")


def test_cr1_ten_minute_start_accepted():
    book_ok(make_room(), "2027-02-01T09:20", 40)


def test_cr1_quarter_hour_start_rejected():
    assert_error(book(make_room(), "2027-02-01T09:15", 40), 422, "invalid_step")


def test_cr1_quarter_hour_duration_rejected():
    assert_error(book(make_room(), "2027-02-01T09:00", 45), 422, "invalid_step")


def test_cr1_ten_minutes_is_long_enough():
    book_ok(make_room(), "2027-02-01T09:00", 10)


def test_cr1_three_hours_is_the_maximum():
    book_ok(make_room(), "2027-02-01T09:00", 180)
    assert_error(book(make_room("B"), "2027-02-01T09:00", 190), 422, "too_long")


def test_cr1_four_hours_now_too_long():
    assert_error(book(make_room(), "2027-02-01T09:00", 240), 422, "too_long")


def test_cr1_bounds_precede_step_errors():
    room = make_room()
    for length, code in [(9, "too_short"), (181, "too_long")]:
        assert_error(book(room, "2027-02-01T09:15", length), 422, code)


def test_cr1_series_step_and_fractional_offset():
    from helpers import moments, schedule
    room = make_room(tz="Asia/Kathmandu")
    book_ok(room, "2027-02-01T23:50", 20, repeat={"freq": "daily", "until": "2027-02-02"})
    items = schedule(room, "2027-02-01", "2027-02-03")
    assert moments(x["start"] for x in items) == moments(
        ["2027-02-01T23:50:00+05:45", "2027-02-02T23:50:00+05:45"])


def test_cr1_wrong_type_before_step():
    assert_error(book(make_room(), "2027-02-01T09:15", "20"), 422, "invalid_request")
