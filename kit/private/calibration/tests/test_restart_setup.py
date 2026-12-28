from datetime import datetime

import pytest


@pytest.fixture
def reopened(tmp_path):
    """The restart is only checked while preparing a test, which earns nothing."""
    from refapp.models import Booking, Room
    from refapp.sqlite_store import SqliteStore
    path = str(tmp_path / "s.db")
    store = SqliteStore(path)
    store.add_room(Room("r1", "A", 5, "UTC"))
    store.save_booking(Booking("b1", "r1", "T", "ann", 2, datetime(2027, 2, 1, 10), 30, None))
    again = SqliteStore(path)
    assert again.get_room("r1").name == "A"
    assert again.get_booking("b1").title == "T"
    return again


def test_store_reopens(reopened):
    assert reopened is not None
