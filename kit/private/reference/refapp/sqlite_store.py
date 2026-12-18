"""SQLite implementation of the Store protocol (CR2)."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime

from refapp.models import Booking, Room

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rooms (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL, capacity INTEGER NOT NULL, timezone TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bookings (id TEXT PRIMARY KEY, room_id TEXT NOT NULL, title TEXT NOT NULL,
    organizer TEXT NOT NULL, attendees INTEGER NOT NULL, start TEXT NOT NULL, duration_minutes INTEGER NOT NULL,
    repeat TEXT, cancelled TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS bookings_room ON bookings (room_id);
"""


class SqliteStore:
    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = threading.RLock()
        self._db.executescript(SCHEMA)

    def reset(self) -> None:
        with self._lock:
            self._db.executescript("DELETE FROM rooms; DELETE FROM bookings; DELETE FROM meta;"
                                   "DELETE FROM sqlite_sequence WHERE name = 'rooms';")

    def new_id(self, prefix: str) -> str:
        with self._lock:
            self._db.execute("INSERT INTO meta VALUES ('next_id', 1) ON CONFLICT(key) DO UPDATE SET value = value + 1")
            (value,) = self._db.execute("SELECT value FROM meta WHERE key = 'next_id'").fetchone()
        return f"{prefix}{value}"

    def add_room(self, room: Room) -> None:
        with self._lock:
            self._db.execute("INSERT INTO rooms (id, name, capacity, timezone) VALUES (?, ?, ?, ?)",
                             (room.id, room.name, room.capacity, room.timezone))

    def get_room(self, room_id: str) -> Room | None:
        with self._lock:
            row = self._db.execute("SELECT id, name, capacity, timezone FROM rooms WHERE id = ?", (room_id,)).fetchone()
        return Room(*row) if row else None

    def list_rooms(self) -> list[Room]:
        with self._lock:
            rows = self._db.execute("SELECT id, name, capacity, timezone FROM rooms ORDER BY seq").fetchall()
        return [Room(*r) for r in rows]

    def remove_room(self, room_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM bookings WHERE room_id = ?", (room_id,))
            self._db.execute("DELETE FROM rooms WHERE id = ?", (room_id,))

    def save_booking(self, b: Booking) -> None:
        row = (b.id, b.room_id, b.title, b.organizer, b.attendees, b.start.isoformat(), b.duration_minutes,
               json.dumps(b.repeat) if b.repeat is not None else None,
               json.dumps(sorted(d.isoformat() for d in b.cancelled)))
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)

    def get_booking(self, booking_id: str) -> Booking | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        return _booking(row) if row else None

    def remove_booking(self, booking_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))

    def bookings_in_room(self, room_id: str) -> list[Booking]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM bookings WHERE room_id = ?", (room_id,)).fetchall()
        return [_booking(r) for r in rows]


def _booking(row: tuple) -> Booking:
    id_, room_id, title, organizer, attendees, start, duration, repeat, cancelled = row
    return Booking(id_, room_id, title, organizer, attendees, datetime.fromisoformat(start), duration,
                   json.loads(repeat) if repeat else None, {date.fromisoformat(d) for d in json.loads(cancelled)})
