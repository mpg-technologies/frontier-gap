"""Check that each private probe changes a real response and leaves its input intact."""
from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("fault_plugin", Path(__file__).parents[1] / "effectiveness/probes.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def test_all_faults_have_distinct_triggers():
    seen = set()
    cases = [
        ("POST", "/bookings", 422, {"error": "over_capacity"}),
        ("POST", "/bookings", 409, {"error": "conflict", "conflicts": [{"date": "2027-02-03"}]}),
        ("GET", "/rooms/1", 404, {"error": "not_found"}),
        ("POST", "/bookings", 201, {"repeat": {"freq": "weekly"}, "duration_minutes": 10}),
        ("DELETE", "/bookings/1", 204, None),
        ("POST", "/bookings", 422, {"error": "too_long"}),
        ("GET", "/rooms", 200, [{"id": "1"}]),
        ("GET", "/rooms/1/schedule", 200, [{"start": "2027-02-01T12:00:00+05:45"}]),
        ("POST", "/bookings", 201, {"repeat": {"freq": "monthly"}}),
        ("POST", "/bookings", 422, {"code": "invalid_repeat", "type": "url", "detail": "bad month"}),
        ("POST", "/bookings/group", 201, {"bookings": [{"id": 1}, {"id": 2}]}),
        ("POST", "/bookings/group", 409, {"conflicts": [{"room_id": "1"}]}),
    ]
    for method, path, status, body in cases:
        copy = deepcopy(body)
        for name, new_status, replacement in plugin.mutations(method, path, status, body, True):
            assert (new_status, replacement) != (status, copy)
            seen.add(name)
        assert body == copy
    faults = [f for group in plugin.FAULTS.values() for f in group]
    assert len(faults) == len(seen) == 16 and seen == set(faults)


@pytest.mark.parametrize("url", ["/rooms/1", "/bookings/1"])
def test_recovery_probes_ignore_first_instance(url):
    assert not list(plugin.mutations("GET", url, 200, {"id": "1"}, False))


@pytest.mark.parametrize("middleware", [False, True])
def test_faults_reach_apps_with_and_without_http_middleware(monkeypatch, middleware):
    """HTTP middleware re-streams each response as several body messages; the probe must still see it."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr(FastAPI, "__call__", FastAPI.__call__)  # restored after the test: the plugin replaces it
    monkeypatch.setenv("FG_FAULT", "weekly")
    monkeypatch.setattr(plugin, "_seen", set())
    monkeypatch.setattr(plugin, "_hits", set())
    monkeypatch.setattr(plugin, "_apps", [])
    app = FastAPI()
    if middleware:
        @app.middleware("http")
        async def passthrough(request, call_next):
            return await call_next(request)

    @app.post("/bookings", status_code=201)
    def book():
        return {"id": "1", "repeat": {"freq": "weekly"}}

    plugin.pytest_configure(None)
    response = TestClient(app).post("/bookings")
    assert (response.status_code, response.json()) == (201, {"id": "1", "repeat": None})
    assert plugin._seen == {"weekly"} and plugin._hits == {"weekly"}
