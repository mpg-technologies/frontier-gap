from helpers import book_ok, client, dates, delete, make_room, needs, reset, restart_app, schedule

pytestmark = needs("CR2")

DAILY = {"freq": "daily", "until": "2027-02-03"}


def test_cr2_rooms_and_bookings_survive_restart():
    room = make_room("Kept", capacity=6, tz="America/New_York")
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    restart_app()
    assert client.get(f"/rooms/{room['id']}").json() == room
    assert client.get(f"/bookings/{b['id']}").json() == b


def test_cr2_cancelled_occurrence_survives_restart():
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    assert delete(f"/bookings/{b['id']}/occurrences/2027-02-02").status_code == 204
    restart_app()
    assert dates(schedule(room, "2027-01-01", "2027-03-01")) == ["2027-02-01", "2027-02-03"]


def test_cr2_new_ids_after_restart_do_not_collide():
    room = make_room()
    first = book_ok(room, "2027-02-01T09:00")
    restart_app()
    second = book_ok(room, "2027-02-02T09:00")
    assert second["id"] != first["id"]
    assert client.get(f"/bookings/{first['id']}").json() == first


def test_cr2_reset_clears_the_database():
    make_room()
    reset()
    restart_app()
    assert client.get("/rooms").json() == []


def test_cr2_cancelled_series_cannot_reappear():
    from helpers import assert_error
    r = make_room()
    b = book_ok(r, "2027-02-01T09:10", 20, repeat=DAILY)
    assert delete(f"/bookings/{b['id']}").status_code == 204
    restart_app()
    assert_error(client.get(f"/bookings/{b['id']}"), 404, "not_found")
    book_ok(r, "2027-02-01T09:10", 20, repeat=DAILY)
    restart_app()
    assert dates(schedule(r, "2027-02-01", "2027-02-05")) == ["2027-02-01", "2027-02-02", "2027-02-03"]


def test_cr2_restart_retains_conflict_index():
    from helpers import book, conflicts
    room = make_room()
    b = book_ok(room, "2027-02-01T09:00", repeat=DAILY)
    restart_app()
    assert conflicts(book(room, "2027-02-01T09:10", 10, repeat=DAILY)) == [
        (f"2027-02-0{i}", b["id"]) for i in range(1, 4)]


def test_cr2_delete_room_survives_restart():
    a, b = make_room("A"), make_room("B")
    assert delete("/rooms/" + a["id"]).status_code == 204
    restart_app()
    assert client.get("/rooms").json() == [b]


def test_cr2_repeated_restart_cycles_keep_only_live_rows():
    room = make_room()
    for i in range(3):
        b = book_ok(room, "2027-02-01T09:00")
        restart_app()
        assert client.get("/bookings/" + b["id"]).json() == b
        assert delete("/bookings/" + b["id"]).status_code == 204
    restart_app()
    assert schedule(room, "2027-02-01", "2027-02-02") == []
