from datetime import datetime


def test_store_keeps_its_rows(tmp_path):
    from refapp.models import Booking, Room
    from refapp.sqlite_store import SqliteStore
    path = str(tmp_path / "s.db")
    store = SqliteStore(path)
    store.add_room(Room("r1", "A", 5, "UTC"))
    store.save_booking(Booking("b1", "r1", "T", "ann", 2, datetime(2027, 2, 1, 10), 30, None))
    again = SqliteStore(path)
    assert again.get_room("r1").name == "A"
    assert again.get_booking("b1").title == "T"
