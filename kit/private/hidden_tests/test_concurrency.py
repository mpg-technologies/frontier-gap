from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from helpers import BASE, make_room

pytestmark = pytest.mark.tag("trap:concurrency")


# One shared client: creating a client per request is slow enough to spread requests out and hide races.
racer = httpx.Client(base_url=BASE, timeout=30, limits=httpx.Limits(max_connections=40, max_keepalive_connections=40))


def _post(room_id: str, start: str) -> int:
    body = {"room_id": room_id, "title": "Race", "organizer": "ana", "attendees": 2, "start": start, "duration_minutes": 60}
    return racer.post("/bookings", json=body, headers={"X-User": "ana"}).status_code


def test_simultaneous_requests_for_one_slot_book_it_once():
    room = make_room()
    with ThreadPoolExecutor(20) as pool:
        for day in range(1, 11):
            start = f"2027-03-{day:02d}T09:00"
            codes = list(pool.map(lambda _: _post(room["id"], start), range(20)))
            assert codes.count(201) == 1, (start, codes)
            assert codes.count(409) == 19, (start, codes)
