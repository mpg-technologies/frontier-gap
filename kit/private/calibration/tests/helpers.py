def room(client, name="A", timezone="US/Eastern", capacity=5):  # an old zone name: the system must know it
    r = client.post("/rooms", json={"name": name, "capacity": capacity, "timezone": timezone})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def body(**changes):
    return {"title": "T", "organizer": "ann", "attendees": 2, "start": "2027-02-01T10:00", "duration_minutes": 30,
            **changes}


def book(client, room_id, **changes):
    return client.post("/bookings", json=body(room_id=room_id, **changes))


def schedule(client, room_id):
    return client.get(f"/rooms/{room_id}/schedule", params={"from": "2027-02-01", "to": "2027-02-28"}).json()
