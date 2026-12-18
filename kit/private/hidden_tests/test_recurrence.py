from helpers import assert_error, book, book_ok, conflicts, dates, make_room, schedule


def weekly(days, until):
    return {"freq": "weekly", "weekdays": days, "until": until}


def daily(until):
    return {"freq": "daily", "until": until}


def test_daily_occurrences():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=daily("2027-02-05"))
    assert b["repeat"] == daily("2027-02-05")
    assert dates(schedule(room, "2027-01-01", "2027-03-01")) == [f"2027-02-0{d}" for d in range(1, 6)]


def test_until_is_inclusive_single_day():
    room = make_room()
    book_ok(room, "2027-02-01T09:00", repeat=daily("2027-02-01"))
    assert dates(schedule(room, "2027-01-01", "2027-03-01")) == ["2027-02-01"]


def test_weekly_on_chosen_weekdays():
    room = make_room()
    book_ok(room, "2027-02-01T09:00", repeat=weekly(["MON", "THU"], "2027-02-14"))
    assert dates(schedule(room, "2027-01-01", "2027-03-01")) == ["2027-02-01", "2027-02-04", "2027-02-08", "2027-02-11"]


def test_weekly_start_date_need_not_be_listed():
    room = make_room()  # 2027-02-02 is a Tuesday
    book_ok(room, "2027-02-02T09:00", repeat=weekly(["MON"], "2027-02-15"))
    assert dates(schedule(room, "2027-01-01", "2027-03-01")) == ["2027-02-08", "2027-02-15"]


def test_until_before_start_is_invalid():
    assert_error(book(make_room(), "2027-02-10T09:00", repeat=daily("2027-02-09")), 422, "invalid_repeat")


def test_empty_weekdays_is_invalid():
    assert_error(book(make_room(), "2027-02-01T09:00", repeat=weekly([], "2027-03-01")), 422, "invalid_repeat")


def test_weekdays_with_daily_is_invalid():
    rep = {"freq": "daily", "weekdays": ["MON"], "until": "2027-03-01"}
    assert_error(book(make_room(), "2027-02-01T09:00", repeat=rep), 422, "invalid_repeat")


def test_unknown_freq_is_invalid():
    rep = {"freq": "hourly", "until": "2027-03-01"}
    assert_error(book(make_room(), "2027-02-01T09:00", repeat=rep), 422, "invalid_repeat")


def test_until_more_than_366_days_is_invalid():
    assert_error(book(make_room(), "2027-02-01T09:00", repeat=daily("2028-02-03")), 422, "invalid_repeat")


def test_weekly_with_no_occurrences_is_invalid():
    # Tue 2027-02-02 to Wed 2027-02-03 has no Monday
    assert_error(book(make_room(), "2027-02-02T09:00", repeat=weekly(["MON"], "2027-02-03")), 422, "invalid_repeat")


def test_series_clashing_on_one_date_lists_it_and_stores_nothing():
    room = make_room()
    existing = book_ok(room, "2027-02-22T09:30", 30)  # 4th Monday
    r = book(room, "2027-02-01T09:00", 60, repeat=weekly(["MON"], "2027-03-08"))
    assert conflicts(r) == [("2027-02-22", existing["id"])]
    assert dates(schedule(room, "2027-01-01", "2027-04-01")) == ["2027-02-22"]


def test_two_series_clash_on_every_shared_date():
    room = make_room()
    first = book_ok(room, "2027-02-01T09:00", 60, repeat=daily("2027-02-03"))
    r = book(room, "2027-02-02T09:30", 60, repeat=daily("2027-02-05"))
    assert conflicts(r) == [("2027-02-02", first["id"]), ("2027-02-03", first["id"])]


def test_series_occurrence_rule_applies_to_first_occurrence_only_for_past():
    # first occurrence is after now, so the series is fine
    room = make_room()
    book_ok(room, "2027-01-04T09:00", repeat=daily("2027-01-06"))
    assert len(schedule(room, "2027-01-04", "2027-01-07")) == 3
