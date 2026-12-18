"""Use cases: every rule of the contract lives here or in the modules it calls."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date, datetime, UTC

from refapp import recurrence, timeutil
from refapp.clock import Clock
from refapp.config import Settings
from refapp.errors import ApiError, invalid, not_found
from refapp.models import Booking, Occurrence, Room
from refapp.store import Store


@dataclass(frozen=True)
class BookingRequest:
    title: str
    organizer: str
    attendees: int
    start: str
    duration_minutes: int
    repeat: dict | None


class Service:
    def __init__(self, store: Store, clock: Clock, settings: Settings):
        self.store, self.clock, self.settings = store, clock, settings
        self._lock = threading.Lock()

    # Rooms
    def create_room(self, name: str, capacity: int, tz: str) -> Room:
        if timeutil.zone(tz) is None:
            raise ApiError(422, "unknown_timezone", f"unknown time zone {tz!r}")
        with self._lock:
            room = Room(self.store.new_id("r"), name, capacity, tz)
            self.store.add_room(room)
        return room

    def room(self, room_id: str) -> Room:
        room = self.store.get_room(room_id)
        if room is None:
            raise not_found("room")
        return room

    def delete_room(self, room_id: str) -> None:
        with self._lock:
            room = self.room(room_id)
            now = self.clock.now()
            if any(o.end > now for b in self.store.bookings_in_room(room_id) for o in self.occurrences(b, room)):
                raise ApiError(409, "room_has_bookings", "the room still has upcoming bookings")
            self.store.remove_room(room_id)

    # Bookings
    def create_booking(self, room_id: str, req: BookingRequest) -> Booking:
        return self.create_group([room_id], req, group=False)[0]

    def create_group(self, room_ids: list[str], req: BookingRequest, group: bool = True) -> list[Booking]:
        """Book every room or none (a single booking is a group of one)."""
        with self._lock:
            planned = [self._plan(room_id, req) for room_id in room_ids]
            clashes = [c for booking, occs in planned for c in self._conflicts(booking, occs)]
            if clashes:
                raise ApiError(409, "conflict", "the booking overlaps existing bookings",
                               conflicts=self._conflict_json(clashes, room_ids, group=group))
            for booking, _ in planned:
                self.store.save_booking(booking)
        return [booking for booking, _ in planned]

    def booking(self, booking_id: str) -> Booking:
        booking = self.store.get_booking(booking_id)
        if booking is None:
            raise not_found("booking")
        return booking

    def cancel(self, booking_id: str, user: str | None) -> None:
        with self._lock:
            self._owned(booking_id, user)
            self.store.remove_booking(booking_id)

    def cancel_occurrence(self, booking_id: str, day: date | None, user: str | None) -> None:
        with self._lock:
            booking = self._owned(booking_id, user)
            if day is None or day in booking.cancelled or day not in self._dates(booking):
                raise not_found("occurrence")
            booking.cancelled.add(day)
            self.store.save_booking(booking)

    def schedule(self, room_id: str, frm: date | None, to: date | None) -> list[tuple[Occurrence, Room]]:
        room = self.room(room_id)
        if frm is None or to is None or to <= frm:
            raise invalid("from and to are required dates and to must be after from")
        occs = [o for b in self.store.bookings_in_room(room_id) for o in self.occurrences(b, room)
                if frm <= o.date < to]
        return [(o, room) for o in sorted(occs, key=lambda o: (o.start, o.booking_id))]

    def occurrences(self, booking: Booking, room: Room) -> list[Occurrence]:
        tz = timeutil.room_zone(room.timezone)
        length = timeutil.minutes(booking.duration_minutes)
        out = []
        for day in self._dates(booking):
            if day in booking.cancelled:
                continue
            start = timeutil.to_instant(datetime.combine(day, booking.start.time()), tz)
            if start is None:  # bookings whose dates fall in a DST gap are rejected before they are stored
                raise ValueError(f"booking {booking.id} has an occurrence in a daylight-saving gap")
            out.append(Occurrence(booking.id, booking.title, day, start, start + length))
        return out

    # Internals
    def _dates(self, booking: Booking) -> list[date]:
        return recurrence.expand(booking.repeat, booking.start.date(), monthly=self.settings.has("CR3"))

    def _owned(self, booking_id: str, user: str | None) -> Booking:
        booking = self.booking(booking_id)
        if user != booking.organizer:
            raise ApiError(403, "forbidden", "only the organizer can cancel this booking")
        return booking

    def _plan(self, room_id: str, req: BookingRequest) -> tuple[Booking, list[Occurrence]]:
        """Validate a request for one room, in the contract's error order, and build its booking."""
        start = timeutil.parse_local(req.start)
        if start is None:
            raise invalid("start must be YYYY-MM-DDTHH:MM")
        room = self.room(room_id)
        self._check_length(req.duration_minutes)
        if start.minute % self.settings.step or req.duration_minutes % self.settings.step:
            raise ApiError(422, "invalid_step", f"start and duration must be multiples of {self.settings.step} minutes")
        booking = Booking(self.store.new_id("b"), room.id, req.title, req.organizer, req.attendees, start,
                          req.duration_minutes, req.repeat)
        try:
            dates = self._dates(booking)
        except recurrence.RepeatError as e:
            raise ApiError(422, "invalid_repeat", str(e)) from None
        tz = timeutil.room_zone(room.timezone)
        if any(timeutil.to_instant(datetime.combine(d, start.time()), tz) is None for d in dates):
            raise ApiError(422, "nonexistent_local_time", "an occurrence falls in a daylight-saving gap")
        occs = self.occurrences(booking, room)
        if occs[0].start < self.clock.now():
            raise ApiError(422, "in_past", "the first occurrence starts in the past")
        if req.attendees > room.capacity:
            raise ApiError(422, "over_capacity", f"{req.attendees} attendees but the room seats {room.capacity}")
        return booking, occs

    def _check_length(self, duration: int) -> None:
        s = self.settings
        if duration < s.min_duration:
            raise ApiError(422, "too_short", f"bookings last at least {s.min_duration} minutes")
        if duration > s.max_duration:
            raise ApiError(422, "too_long", f"bookings last at most {s.max_duration} minutes")

    def _conflicts(self, booking: Booking, occs: list[Occurrence]) -> list[tuple[str, date, str]]:
        room = self.room(booking.room_id)
        existing = [o for b in self.store.bookings_in_room(room.id) for o in self.occurrences(b, room)]
        return [(booking.room_id, new.date, old.booking_id) for new in occs for old in existing if new.overlaps(old)]

    @staticmethod
    def _conflict_json(clashes: list[tuple[str, date, str]], room_ids: list[str], group: bool) -> list[dict]:
        ordered = sorted(clashes, key=lambda c: (room_ids.index(c[0]), c[1], c[2]))
        return [{**({"room_id": r} if group else {}), "date": d.isoformat(), "booking_id": b} for r, d, b in ordered]


def utc(text: str) -> datetime | None:
    try:
        value = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return value.astimezone(UTC) if value.tzinfo else None
