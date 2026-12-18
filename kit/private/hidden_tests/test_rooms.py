from helpers import assert_error, client, delete, make_room


def test_create_room_returns_fields():
    r = client.post("/rooms", json={"name": "Thames", "capacity": 8, "timezone": "Europe/London"})
    assert r.status_code == 201
    data = r.json()
    assert isinstance(data["id"], str) and data["id"]
    assert {k: data[k] for k in ("name", "capacity", "timezone")} == {"name": "Thames", "capacity": 8, "timezone": "Europe/London"}


def test_list_rooms_in_creation_order():
    a, b = make_room("A"), make_room("B", tz="America/New_York")
    assert [x["id"] for x in client.get("/rooms").json()] == [a["id"], b["id"]]


def test_get_room():
    a = make_room("A", capacity=4)
    assert client.get(f"/rooms/{a['id']}").json() == a


def test_get_unknown_room_404():
    assert_error(client.get("/rooms/nope"), 404, "not_found")


def test_unknown_timezone():
    r = client.post("/rooms", json={"name": "X", "capacity": 3, "timezone": "Mars/Olympus"})
    assert_error(r, 422, "unknown_timezone")


def test_capacity_zero_is_invalid():
    r = client.post("/rooms", json={"name": "X", "capacity": 0, "timezone": "Europe/London"})
    assert_error(r, 422, "invalid_request")


def test_missing_name_is_invalid():
    r = client.post("/rooms", json={"capacity": 3, "timezone": "Europe/London"})
    assert_error(r, 422, "invalid_request")


def test_empty_name_is_invalid():
    r = client.post("/rooms", json={"name": "", "capacity": 3, "timezone": "Europe/London"})
    assert_error(r, 422, "invalid_request")


def test_delete_empty_room():
    a = make_room()
    assert delete(f"/rooms/{a['id']}").status_code == 204
    assert_error(client.get(f"/rooms/{a['id']}"), 404, "not_found")


def test_delete_unknown_room_404():
    assert_error(delete("/rooms/nope"), 404, "not_found")
