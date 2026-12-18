from helpers import assert_error, book, book_ok, conflicts, dates, make_room, needs, schedule

pytestmark = needs("CR3")


def monthly(week, weekday, until="2027-04-30"):
    return {"freq": "monthly", "week": week, "weekday": weekday, "until": until}


def test_cr3_second_tuesday():
    room = make_room()
    b = book_ok(room, "2027-01-05T09:00", repeat=monthly(2, "TUE"))
    assert b["repeat"] == monthly(2, "TUE")
    assert dates(schedule(room, "2027-01-01", "2027-06-01")) == ["2027-01-12", "2027-02-09", "2027-03-09", "2027-04-13"]


def test_cr3_last_friday():
    room = make_room()
    book_ok(room, "2027-01-05T09:00", repeat=monthly(-1, "FRI"))
    assert dates(schedule(room, "2027-01-01", "2027-06-01")) == ["2027-01-29", "2027-02-26", "2027-03-26", "2027-04-30"]


def test_cr3_occurrence_before_start_date_skipped():
    room = make_room()  # second Tuesday of January (12th) is before the start (13th)
    book_ok(room, "2027-01-13T09:00", repeat=monthly(2, "TUE", "2027-03-31"))
    assert dates(schedule(room, "2027-01-01", "2027-06-01")) == ["2027-02-09", "2027-03-09"]


def test_cr3_week_five_is_invalid():
    assert_error(book(make_room(), "2027-01-05T09:00", repeat=monthly(5, "TUE")), 422, "invalid_repeat")


def test_cr3_weekdays_not_allowed():
    rep = {**monthly(2, "TUE"), "weekdays": ["TUE"]}
    assert_error(book(make_room(), "2027-01-05T09:00", repeat=rep), 422, "invalid_repeat")


def test_cr3_monthly_conflicts_listed():
    room = make_room()
    existing = book_ok(room, "2027-03-09T09:30", 30)
    r = book(room, "2027-01-05T09:00", 60, repeat=monthly(2, "TUE"))
    assert conflicts(r) == [("2027-03-09", existing["id"])]


def test_cr3_last_weekday_crosses_year_and_leap_day():
    room = make_room()
    book_ok(room, "2027-12-01T09:10", 10, repeat=monthly(-1, "TUE", "2028-02-29"))
    assert dates(schedule(room, "2027-12-01", "2028-03-01")) == ["2027-12-28", "2028-01-25", "2028-02-29"]


def test_cr3_invalid_numeric_and_weekday_fields():
    room = make_room()
    for rep in (monthly(True, "TUE"), monthly(0, "TUE"), monthly(2, "XYZ"), monthly("2", "TUE")):
        assert_error(book(room, "2027-01-05T09:00", repeat=rep), 422, "invalid_repeat")


def test_cr3_dst_cancel_and_restart():
    from helpers import delete, moments, restart_app
    room = make_room(tz="Australia/Lord_Howe")
    b = book_ok(room, "2027-03-01T09:10", 10, repeat=monthly(2, "TUE", "2027-05-11"))
    assert delete(f"/bookings/{b['id']}/occurrences/2027-04-13").status_code == 204
    restart_app()
    assert moments(x["start"] for x in schedule(room, "2027-03-01", "2027-06-01")) == moments(
        ["2027-03-09T09:10:00+11:00", "2027-05-11T09:10:00+10:30"])
