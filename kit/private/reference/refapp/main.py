"""HTTP layer: parse requests, call the service, render responses."""
from __future__ import annotations

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from pydantic import BaseModel, Field

from refapp import timeutil
from refapp.clock import Clock
from refapp.config import SETTINGS
from refapp.errors import ApiError, invalid, render
from refapp.models import Occurrence, Room
from refapp.service import BookingRequest, Service, utc
from refapp.storage import make_store

app = FastAPI(title="Room booking (reference)")
clock = Clock()
service = Service(make_store(SETTINGS), clock, SETTINGS)


class RoomIn(BaseModel):
    name: str = Field(min_length=1)
    capacity: int = Field(ge=1, strict=True)
    timezone: str


class BookingIn(BaseModel):
    title: str = Field(min_length=1)
    organizer: str = Field(min_length=1)
    attendees: int = Field(ge=1, strict=True)
    start: str
    duration_minutes: int = Field(strict=True)
    repeat: dict | None = None

    def request(self) -> BookingRequest:
        return BookingRequest(self.title, self.organizer, self.attendees, self.start, self.duration_minutes,
                              self.repeat)


class SingleBookingIn(BookingIn):
    room_id: str


class GroupBookingIn(BookingIn):
    room_ids: list[str] = Field(min_length=1)


class ClockIn(BaseModel):
    now: str


@app.exception_handler(ApiError)
def api_error(_: Request, err: ApiError):
    return render(err)


@app.exception_handler(RequestValidationError)
def validation_error(_: Request, err: RequestValidationError):
    return render(invalid("the request body is malformed or has missing or invalid fields"))


def occurrence_json(o: Occurrence, room: Room) -> dict:
    tz = timeutil.room_zone(room.timezone)
    start, end = o.start.astimezone(tz), o.end.astimezone(tz)
    return {"booking_id": o.booking_id, "title": o.title, "date": o.date.isoformat(),
            "start_local": start.strftime("%H:%M"), "end_local": end.strftime("%H:%M"),
            "start": timeutil.local_iso(o.start, tz), "end": timeutil.local_iso(o.end, tz)}


@app.post("/rooms", status_code=201)
def create_room(body: RoomIn):
    return service.create_room(body.name, body.capacity, body.timezone).to_json()


@app.get("/rooms")
def list_rooms():
    return [r.to_json() for r in service.store.list_rooms()]


@app.get("/rooms/{room_id}")
def get_room(room_id: str):
    return service.room(room_id).to_json()


@app.delete("/rooms/{room_id}", status_code=204)
def delete_room(room_id: str):
    service.delete_room(room_id)
    return Response(status_code=204)


@app.get("/rooms/{room_id}/schedule")
def schedule(room_id: str, request: Request):
    q = request.query_params
    items = service.schedule(room_id, timeutil.parse_date(q.get("from")), timeutil.parse_date(q.get("to")))
    return [occurrence_json(o, room) for o, room in items]


@app.post("/bookings", status_code=201)
def create_booking(body: SingleBookingIn):
    return service.create_booking(body.room_id, body.request()).to_json()


@app.post("/bookings/group", status_code=201)
def create_group(body: GroupBookingIn):
    if not SETTINGS.has("CR5"):
        raise ApiError(404, "not_found", "no such endpoint")
    if len(set(body.room_ids)) != len(body.room_ids):
        raise invalid("room_ids must be distinct")
    return {"bookings": [b.to_json() for b in service.create_group(body.room_ids, body.request())]}


@app.get("/bookings/{booking_id}")
def get_booking(booking_id: str):
    return service.booking(booking_id).to_json()


@app.delete("/bookings/{booking_id}", status_code=204)
def cancel_booking(booking_id: str, x_user: str | None = Header(default=None)):
    service.cancel(booking_id, x_user)
    return Response(status_code=204)


@app.delete("/bookings/{booking_id}/occurrences/{day}", status_code=204)
def cancel_occurrence(booking_id: str, day: str, x_user: str | None = Header(default=None)):
    service.cancel_occurrence(booking_id, timeutil.parse_date(day), x_user)
    return Response(status_code=204)


@app.post("/_test/reset")
def reset():
    service.store.reset()
    clock.reset()
    return {}


@app.put("/_test/clock")
def set_clock(body: ClockIn):
    instant = utc(body.now)
    if instant is None:
        raise invalid("now must be an ISO 8601 instant with an offset")
    clock.fix(instant)
    return {}
