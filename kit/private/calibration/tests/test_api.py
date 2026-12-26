from helpers import body, book, room, schedule


def test_capacity_and_length(client):
    r = room(client)
    full = book(client, r, attendees=6)
    assert (full.status_code, full.json()["code"]) == (422, "over_capacity")
    long = book(client, r, duration_minutes=200)
    assert (long.status_code, long.json()["code"]) == (422, "too_long")
    assert long.json()["type"] != "about:blank" and long.json()["detail"]


def test_conflict_lists_the_dates(client):
    r = room(client)
    assert book(client, r).status_code == 201
    second = book(client, r)
    assert second.status_code == 409 and len(second.json()["conflicts"]) == 1


def test_repeats(client):
    r = room(client)
    weekly = {"freq": "weekly", "weekdays": ["MON"], "until": "2027-02-08"}
    monthly = {"freq": "monthly", "week": 1, "weekday": "TUE", "until": "2027-03-31"}
    assert book(client, r, repeat=weekly).json()["repeat"] == weekly
    assert book(client, r, start="2027-02-02T10:00", repeat=monthly).json()["repeat"] == monthly
    bad = book(client, r, repeat={**monthly, "week": 9})
    assert (bad.status_code, bad.json()["code"]) == (422, "invalid_repeat")


def test_schedule_is_in_room_time(client):
    r = room(client)
    book(client, r)
    assert schedule(client, r)[0]["start"] == "2027-02-01T10:00:00-05:00"


def test_cancel_and_missing(client):
    r = room(client)
    b = book(client, r).json()["id"]
    assert client.delete(f"/bookings/{b}", headers={"X-User": "ann"}).status_code == 204
    assert client.get(f"/bookings/{b}").status_code == 404


def test_groups(client):
    a, b = room(client), room(client, "B")
    group = client.post("/bookings/group", json=body(room_ids=[a, b]))
    assert [x["room_id"] for x in group.json()["bookings"]] == [a, b]
    again = client.post("/bookings/group", json=body(room_ids=[a, b]))
    assert again.status_code == 409 and {c["room_id"] for c in again.json()["conflicts"]} == {a, b}
