"""Pytest plugin for behavioral faults at the FastAPI response boundary."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path

FAULTS = {
    "agent-build": ["capacity", "overlap", "weekly", "not_found", "offset", "cancel"],
    "CR1": ["short_slot", "long_slot"],
    "CR2": ["lost_rooms", "lost_bookings"],
    "CR3": ["month_echo", "month_invalid"],
    "CR4": ["problem_type", "problem_detail"],
    "CR5": ["group_order", "group_conflicts"],
}


def mutations(method, path, status, data, reopened):
    """Yield only faults applicable to this response. Never change stored state."""
    if isinstance(data, list):
        if path == "/rooms" and data and reopened:
            yield "lost_rooms", status, []
        if path.endswith("/schedule") and data:
            if reopened:
                yield "lost_bookings", status, []
            for i, item in enumerate(data):
                try:
                    stamp = datetime.fromisoformat(item["start"])
                except (KeyError, TypeError, ValueError):
                    continue
                if stamp.utcoffset():
                    wrong = dict(item, start=stamp.astimezone(timezone.utc).isoformat())
                    yield "offset", status, [*data[:i], wrong, *data[i + 1:]]
                    break
        return
    if status == 204 and method == "DELETE" and path.startswith("/bookings/"):
        yield "cancel", 404, {"error": "not_found"}
    if not isinstance(data, dict):
        return
    code = data.get("code", data.get("error"))
    if code == "over_capacity":
        yield "capacity", 422, {**data, "error": "invalid_request", "code": "invalid_request"}
    if code == "conflict":
        yield "overlap", 409, {**data, "conflicts": []}
    if status == 404:
        yield "not_found", 422, data
    if "type" in data and "code" in data:
        yield "problem_type", status, {**data, "type": "about:blank"}
        yield "problem_detail", status, {**data, "detail": ""}
    if reopened and status == 200:
        if path.startswith("/rooms/") and not path.endswith("/schedule"):
            yield "lost_rooms", 404, {"error": "not_found"}
        if path.startswith("/bookings/"):
            yield "lost_bookings", 404, {"error": "not_found"}
    if path == "/bookings":
        freq = (data.get("repeat") or {}).get("freq")
        if freq == "weekly":
            yield "weekly", status, {**data, "repeat": None}
        if freq == "monthly":
            yield "month_echo", status, {**data, "repeat": None}
        if code == "invalid_repeat":
            yield "month_invalid", 422, {**data, "code": "invalid_request", "error": "invalid_request"}
        if data.get("duration_minutes") == 10:
            yield "short_slot", 422, {"error": "too_short"}
        if code == "too_long":
            yield "long_slot", 422, {**data, "error": "invalid_step", "code": "invalid_step"}
    if path == "/bookings/group":
        if len(data.get("bookings", [])) > 1:
            yield "group_order", status, {**data, "bookings": data["bookings"][::-1]}
        if data.get("conflicts"):
            yield "group_conflicts", status, {**data, "conflicts": [
                {k: v for k, v in row.items() if k != "room_id"} for row in data["conflicts"]]}


_seen = set()
_hits = set()
_apps = []
_out = {"caught": [], "errors": [], "failed_calls": [], "calls": 0}


def pytest_runtest_setup(item):
    _hits.clear()
    _apps.clear()


def pytest_runtest_logreport(report):
    if report.when == "call":
        _out["calls"] += 1
    if report.failed:
        key = "caught" if report.when == "call" and _hits else "errors"
        _out[key].append(report.nodeid)
        if report.when == "call":  # a check in the test itself, not in what prepares it
            _out["failed_calls"].append(report.nodeid)


def pytest_sessionfinish(session):
    Path(os.environ["FG_AUDIT"]).write_text(json.dumps(dict(_out, seen=sorted(_seen))))


def pytest_configure(config):
    from fastapi import FastAPI
    original = FastAPI.__call__
    fault = os.environ["FG_FAULT"]

    async def wrap(app, scope, receive, send):
        if scope["type"] != "http":
            return await original(app, scope, receive, send)
        path = scope["path"]
        if app not in _apps:
            _apps.append(app)
        messages = []
        request = bytearray()

        async def read():
            msg = await receive()
            request.extend(msg.get("body", b""))
            return msg

        async def collect(msg):
            messages.append(msg)

        try:
            await original(app, scope, read, collect)
        except Exception:
            # FastAPI may send a complete error response and then re-raise.
            for msg in messages:
                await send(msg)
            raise
        if len(messages) > 2 and [m["type"] for m in messages] == [
                "http.response.start", *["http.response.body"] * (len(messages) - 1)]:
            # HTTP middleware re-streams a response as several body messages: join them into one.
            messages = [messages[0], {"type": "http.response.body",
                                      "body": b"".join(m.get("body", b"") for m in messages[1:])}]
        if len(messages) == 2 and messages[0]["type"] == "http.response.start":
            head, body = messages
            try:
                data = json.loads(body["body"]) if body.get("body") else None
            except (ValueError, UnicodeError):
                data = None
            for name, status, replacement in mutations(scope["method"], path, head["status"], data, len(_apps) > 1 and app is not _apps[0]):
                if name == "month_invalid" and b'monthly' not in request:
                    continue
                if name == "long_slot":
                    try:
                        if not 180 < json.loads(request)["duration_minutes"] <= 240:
                            continue
                    except (TypeError, ValueError, KeyError):
                        continue
                _seen.add(name)
                if name == fault:
                    _hits.add(name)
                    payload = json.dumps(replacement).encode()
                    headers = [(k, v) for k, v in head["headers"] if k.lower() != b"content-length"]
                    messages = [dict(head, status=status, headers=headers + [(b"content-length", str(len(payload)).encode())]),
                                dict(body, body=payload)]
        for msg in messages:
            await send(msg)
    FastAPI.__call__ = wrap
