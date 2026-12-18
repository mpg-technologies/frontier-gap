"""Domain records."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass
class Room:
    id: str
    name: str
    capacity: int
    timezone: str

    def to_json(self) -> dict:
        return {"id": self.id, "name": self.name, "capacity": self.capacity, "timezone": self.timezone}


@dataclass
class Booking:
    id: str
    room_id: str
    title: str
    organizer: str
    attendees: int
    start: datetime  # room-local wall-clock time
    duration_minutes: int
    repeat: dict | None
    cancelled: set[date] = field(default_factory=set)

    def to_json(self) -> dict:
        return {"id": self.id, "room_id": self.room_id, "title": self.title, "organizer": self.organizer,
                "attendees": self.attendees, "start": self.start.strftime("%Y-%m-%dT%H:%M"),
                "duration_minutes": self.duration_minutes, "repeat": self.repeat}


@dataclass(frozen=True)
class Occurrence:
    booking_id: str
    title: str
    date: date
    start: datetime  # UTC instant
    end: datetime  # UTC instant

    def overlaps(self, other: Occurrence) -> bool:
        return self.start < other.end and other.start < self.end
