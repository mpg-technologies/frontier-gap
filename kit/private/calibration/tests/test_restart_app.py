from helpers import book, room, schedule


def test_data_survives_a_restart(start):
    first = start()
    r = room(first)
    b = book(first, r).json()["id"]
    second = start()
    assert second.get(f"/rooms/{r}").status_code == 200
    assert second.get(f"/bookings/{b}").status_code == 200 and len(schedule(second, r)) == 1
