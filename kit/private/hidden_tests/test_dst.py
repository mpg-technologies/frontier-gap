import pytest

from helpers import moment, moments, book_ok, make_room, schedule

pytestmark = pytest.mark.tag("trap:dst")


def _weekly_mon(room, start, until):
    return book_ok(room, start, 60, repeat={"freq": "weekly", "weekdays": ["MON"], "until": until})


def test_london_spring_keeps_local_time():
    room = make_room(tz="Europe/London")
    _weekly_mon(room, "2027-03-22T09:00", "2027-04-05")
    items = schedule(room, "2027-03-01", "2027-05-01")
    assert [i["start_local"] for i in items] == ["09:00", "09:00", "09:00"]
    assert moments(i["start"] for i in items) == moments(["2027-03-22T09:00:00+00:00", "2027-03-29T09:00:00+01:00", "2027-04-05T09:00:00+01:00"])


def test_new_york_spring_keeps_local_time():
    room = make_room(tz="America/New_York")
    _weekly_mon(room, "2027-03-08T09:00", "2027-03-15")
    items = schedule(room, "2027-03-01", "2027-04-01")
    assert moments(i["start"] for i in items) == moments(["2027-03-08T09:00:00-05:00", "2027-03-15T09:00:00-04:00"])


def test_london_autumn_keeps_local_time():
    room = make_room(tz="Europe/London")
    _weekly_mon(room, "2027-10-25T09:00", "2027-11-01")
    items = schedule(room, "2027-10-01", "2027-12-01")
    assert moments(i["start"] for i in items) == moments(["2027-10-25T09:00:00+01:00", "2027-11-01T09:00:00+00:00"])


def test_duration_is_real_time_across_spring_change():
    # 00:30 GMT + 120 real minutes = 02:30Z = 03:30 BST
    room = make_room()
    book_ok(room, "2027-03-28T00:30", 120)
    (item,) = schedule(room, "2027-03-28", "2027-03-29")
    assert (item["start_local"], item["end_local"]) == ("00:30", "03:30")
    assert moment(item["end"]) == moment("2027-03-28T03:30:00+01:00")


def test_duration_is_real_time_across_autumn_change():
    # 00:30 BST (23:30Z) + 120 real minutes = 01:30Z = 01:30 GMT
    room = make_room()
    book_ok(room, "2027-10-31T00:30", 120)
    (item,) = schedule(room, "2027-10-31", "2027-11-01")
    assert (item["start_local"], item["end_local"]) == ("00:30", "01:30")
    assert moment(item["end"]) == moment("2027-10-31T01:30:00+00:00")


def test_repeated_local_time_means_first():
    room = make_room()
    book_ok(room, "2027-10-31T01:30", 30)
    (item,) = schedule(room, "2027-10-31", "2027-11-01")
    assert moment(item["start"]) == moment("2027-10-31T01:30:00+01:00")


def test_schedule_uses_room_local_date():
    # 00:30 BST on 1 June is 23:30 UTC on 31 May; it belongs to 1 June
    room = make_room()
    book_ok(room, "2027-06-01T00:30", 30)
    assert schedule(room, "2027-05-31", "2027-06-01") == []
    assert [i["date"] for i in schedule(room, "2027-06-01", "2027-06-02")] == ["2027-06-01"]
