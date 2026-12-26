from helpers import book, room


def test_restarts_without_checking(start):
    first = start()
    r = room(first)
    b = book(first, r).json()["id"]
    second = start()
    second.get(f"/rooms/{r}")
    second.get(f"/bookings/{b}")
