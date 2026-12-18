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
