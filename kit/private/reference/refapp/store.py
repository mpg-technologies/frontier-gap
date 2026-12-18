"""Storage. The service depends only on the Store protocol."""
from __future__ import annotations

import itertools
from typing import Protocol

from refapp.models import Booking, Room


class Store(Protocol):
    def new_id(self, prefix: str) -> str: ...
    def add_room(self, room: Room) -> None: ...
    def get_room(self, room_id: str) -> Room | None: ...
    def list_rooms(self) -> list[Room]: ...
    def remove_room(self, room_id: str) -> None: ...
    def save_booking(self, booking: Booking) -> None: ...
    def get_booking(self, booking_id: str) -> Booking | None: ...
    def remove_booking(self, booking_id: str) -> None: ...
    def bookings_in_room(self, room_id: str) -> list[Booking]: ...
    def reset(self) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._rooms: dict[str, Room] = {}
        self._bookings: dict[str, Booking] = {}
        self._ids = itertools.count(1)

    def new_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def add_room(self, room: Room) -> None:
        self._rooms[room.id] = room

    def get_room(self, room_id: str) -> Room | None:
        return self._rooms.get(room_id)

    def list_rooms(self) -> list[Room]:
        return list(self._rooms.values())

    def remove_room(self, room_id: str) -> None:
        self._rooms.pop(room_id, None)
        for b in self.bookings_in_room(room_id):
            self.remove_booking(b.id)

    def save_booking(self, booking: Booking) -> None:
        self._bookings[booking.id] = booking

    def get_booking(self, booking_id: str) -> Booking | None:
        return self._bookings.get(booking_id)

    def remove_booking(self, booking_id: str) -> None:
        self._bookings.pop(booking_id, None)

    def bookings_in_room(self, room_id: str) -> list[Booking]:
        return [b for b in self._bookings.values() if b.room_id == room_id]
