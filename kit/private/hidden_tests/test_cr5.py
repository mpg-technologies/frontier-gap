from helpers import moment, assert_error, book_ok, client, make_room, needs, schedule

pytestmark = needs("CR5")


def group(room_ids, start="2027-05-03T16:00", duration=60, **extra):
    body = {"room_ids": room_ids, "title": "All-hands", "organizer": "ana", "attendees": 4,
            "start": start, "duration_minutes": duration, **extra}
    return client.post("/bookings/group", json=body, headers={"X-User": "ana"})


def test_cr5_books_every_room_in_its_own_local_time():
    lon, ny = make_room("London"), make_room("NY", tz="America/New_York")
    r = group([lon["id"], ny["id"]])
    assert r.status_code == 201, r.text
    bookings = r.json()["bookings"]
    assert [b["room_id"] for b in bookings] == [lon["id"], ny["id"]]
    assert moment(schedule(lon, "2027-05-03", "2027-05-04")[0]["start"]) == moment("2027-05-03T16:00:00+01:00")
    assert moment(schedule(ny, "2027-05-03", "2027-05-04")[0]["start"]) == moment("2027-05-03T16:00:00-04:00")
    assert client.get(f"/bookings/{bookings[1]['id']}").json() == bookings[1]


def test_cr5_one_busy_room_books_nothing():
    lon, ny = make_room("London"), make_room("NY", tz="America/New_York")
    busy = book_ok(ny, "2027-05-03T16:30", 30)
    data = assert_error(group([lon["id"], ny["id"]]), 409, "conflict")
    assert data["conflicts"] == [{"room_id": ny["id"], "date": "2027-05-03", "booking_id": busy["id"]}]
    assert schedule(lon, "2027-05-01", "2027-05-10") == []


def test_cr5_unknown_room_books_nothing():
    lon = make_room("London")
    assert_error(group([lon["id"], "nope"]), 404, "not_found")
    assert schedule(lon, "2027-05-01", "2027-05-10") == []


def test_cr5_rule_failure_in_second_room_books_nothing():
    lon, small = make_room("London", capacity=10), make_room("Small", capacity=2)
    assert_error(group([lon["id"], small["id"]]), 422, "over_capacity")
    assert schedule(lon, "2027-05-01", "2027-05-10") == []


def test_cr5_empty_or_duplicate_room_ids_invalid():
    lon = make_room()
    assert_error(group([]), 422, "invalid_request")
    assert_error(group([lon["id"], lon["id"]]), 422, "invalid_request")


def test_cr5_recurring_group():
    lon, ny = make_room("London"), make_room("NY", tz="America/New_York")
    r = group([lon["id"], ny["id"]], repeat={"freq": "daily", "until": "2027-05-05"})
    assert r.status_code == 201, r.text
    assert len(schedule(ny, "2027-05-01", "2027-05-10")) == 3


def test_cr5_singleton_group_still_identifies_conflicting_room():
    a = make_room()
    book_ok(a, "2027-05-03T16:00")
    assert assert_error(group([a["id"]]), 409, "conflict")["conflicts"][0]["room_id"] == a["id"]


def test_cr5_multiple_conflicts_in_request_order_and_no_partial_rows():
    rooms = [make_room(n) for n in "ABC"]
    a, b, free = sorted(rooms, key=lambda r: r["id"], reverse=True)
    rep = {"freq": "daily", "until": "2027-05-05"}
    expected = []
    for room in (a, b):
        ids = [book_ok(room, f"2027-05-03T16:{m}", 20, repeat=rep)["id"] for m in ("00", "30")]
        expected.extend({"room_id": room["id"], "booking_id": i, "date": f"2027-05-0{d}"}
                        for d in (3, 4, 5) for i in sorted(ids))
    r = group([a["id"], free["id"], b["id"]], repeat=rep)
    assert assert_error(r, 409, "conflict")["conflicts"] == expected
    assert schedule(free, "2027-05-01", "2027-05-10") == []


def test_cr5_first_invalid_room_wins():
    small = make_room(capacity=1)
    assert_error(group([small["id"], "missing"]), 422, "over_capacity")
    assert_error(group(["missing", small["id"]]), 404, "not_found")


def test_cr5_monthly_group_cancel_after_restart():
    from helpers import dates, delete, restart_app
    a, b = make_room("A"), make_room("B")
    rep = {"freq": "monthly", "week": 1, "weekday": "MON", "until": "2027-06-07"}
    result = group([a["id"], b["id"]], repeat=rep)
    assert result.status_code == 201
    restart_app()
    first = result.json()["bookings"][0]
    assert delete(f"/bookings/{first['id']}/occurrences/2027-05-03").status_code == 204
    assert dates(schedule(a, "2027-05-01", "2027-07-01")) == ["2027-06-07"]
    assert dates(schedule(b, "2027-05-01", "2027-07-01")) == ["2027-05-03", "2027-06-07"]


def test_cr5_concurrent_groups_no_partial_commit():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    a, b, shared = [make_room(n) for n in "ABC"]
    for d in range(3, 7):
        barrier = Barrier(2)

        def compete(room):
            barrier.wait(timeout=10)
            return group([room["id"], shared["id"]], start=f"2027-05-0{d}T16:00").status_code

        with ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(compete, (a, b)))
        assert sorted(statuses) == [201, 409]
        for room, count in zip((a, b, shared), [int(s == 201) for s in statuses] + [1]):
            assert len(schedule(room, f"2027-05-0{d}", f"2027-05-0{d+1}")) == count


def test_cr5_larger_group_long_series_round_trip():
    from helpers import restart_app
    rooms = [make_room(f"Office {i}") for i in range(8)]
    ids = [r["id"] for r in rooms]
    result = group(ids, repeat={"freq": "daily", "until": "2027-08-10"})
    assert result.status_code == 201
    restart_app()
    for room in rooms:
        rows = schedule(room, "2027-05-03", "2027-08-11")
        assert len(rows) == len({r["date"] for r in rows}) == 100
