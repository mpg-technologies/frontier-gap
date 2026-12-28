"""HTTP-only helpers for the hidden tests. Never import app code."""
from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import datetime, timedelta
from dataclasses import dataclass

import httpx

BASE = os.environ["FG_BASE_URL"]
CRS = {c for c in os.environ.get("FG_CRS", "").split(",") if c}
NOW = "2027-01-04T08:00:00+00:00"

client = httpx.Client(base_url=BASE, timeout=15, headers={"X-User": "ana"})


@dataclass(frozen=True)
class Rules:
    step: int
    min: int
    max: int


def rules() -> Rules:
    return Rules(10, 10, 180) if "CR1" in CRS else Rules(15, 15, 240)


def reset() -> None:
    assert client.post("/_test/reset").status_code == 200


def set_now(iso: str) -> None:
    assert client.put("/_test/clock", json={"now": iso}).status_code == 200


def make_room(name: str = "Thames", capacity: int = 10, tz: str = "Europe/London") -> dict:
    r = client.post("/rooms", json={"name": name, "capacity": capacity, "timezone": tz})
    assert r.status_code == 201, r.text
    return r.json()


def book(room: dict | str, start: str, duration: int = 60, *, user: str = "ana", organizer: str | None = None,
         attendees: int = 2, title: str = "Meeting", repeat: dict | None = None, raw: dict | None = None) -> httpx.Response:
    room_id = room["id"] if isinstance(room, dict) else room
    body = {"room_id": room_id, "title": title, "organizer": organizer or user, "attendees": attendees,
            "start": start, "duration_minutes": duration}
    if repeat is not None:
        body["repeat"] = repeat
    if raw is not None:
        body = raw
    return client.post("/bookings", json=body, headers={"X-User": user})


def book_ok(*args, **kwargs) -> dict:
    r = book(*args, **kwargs)
    assert r.status_code == 201, r.text
    return r.json()


def body(resp: httpx.Response) -> dict:
    return resp.json()


def assert_error(resp: httpx.Response, status: int, code: str) -> dict:
    assert resp.status_code == status, f"expected {status} {code}, got {resp.status_code}: {resp.text}"
    data = resp.json()
    if "CR4" in CRS:
        assert resp.headers["content-type"].startswith("application/problem+json"), resp.headers["content-type"]
        assert data["code"] == code, data
        assert data["status"] == status, data
    else:
        assert data["error"] == code, data
        assert isinstance(data.get("message"), str) and data["message"], data
    return data


def conflicts(resp: httpx.Response) -> list[tuple[str, str]]:
    data = assert_error(resp, 409, "conflict")
    return [(c["date"], c["booking_id"]) for c in data["conflicts"]]


def schedule(room: dict | str, frm: str, to: str) -> list[dict]:
    room_id = room["id"] if isinstance(room, dict) else room
    r = client.get(f"/rooms/{room_id}/schedule", params={"from": frm, "to": to})
    assert r.status_code == 200, r.text
    return r.json()


def dates(items: list[dict]) -> list[str]:
    return [i["date"] for i in items]


def delete(path: str, user: str = "ana") -> httpx.Response:
    return client.delete(path, headers={"X-User": user})


def needs(cr: str):
    """Mark a test as belonging to a change request; it runs only when that CR is active."""
    import pytest

    return [pytest.mark.tag(f"cr:{cr}"), pytest.mark.skipif(cr not in CRS, reason=f"{cr} not active")]


def stop_app() -> None:
    from pathlib import Path

    from fg.runner import stop_app_pid

    stop_app_pid(int(Path(os.environ["FG_APP_PIDFILE"]).read_text()))


def restart_app(db=None) -> None:
    """Stop and start the app process (lifecycle only; never touches app code). Data is NOT reset.
    ``db``: another FG_DB_PATH to start it with."""
    import time
    from pathlib import Path

    from fg.runner import start_app

    stop_app()
    pidfile = Path(os.environ["FG_APP_PIDFILE"])
    env = {"FG_CRS": os.environ["FG_CRS"], "FG_DB_PATH": str(db or os.environ["FG_DB_PATH"])}
    proc = start_app(Path(os.environ["FG_APP_DIR"]), int(os.environ["FG_PORT"]), env, Path(os.environ["FG_APP_LOG"]))
    pidfile.write_text(str(proc.pid))
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{BASE}/rooms", timeout=2).status_code == 200:
                set_now(NOW)  # the clock is not persisted (CR2); without this, dates after the real today break
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise AssertionError("app did not come back after restart")


def moment(text: str) -> tuple[datetime, timedelta | None]:
    """An ISO 8601 timestamp as (instant, UTC offset): any valid spelling ("Z", "+00:00", no seconds) compares equal."""
    value = datetime.fromisoformat(text)
    return value, value.utcoffset()


def moments(texts: Iterable[str]) -> list[tuple[datetime, timedelta | None]]:
    return [moment(t) for t in texts]
