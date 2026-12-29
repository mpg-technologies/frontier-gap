"""Pytest plugin: record each test's outcome and its @pytest.mark.tag(...) tags to $FG_RESULTS."""
import json
import os

import pytest

_results: dict[str, dict] = {}


def _save():
    """After every test, so that a suite stopped by its time limit still says what passed."""
    path = os.environ.get("FG_RESULTS")
    if path:
        with open(f"{path}.tmp", "w") as f:
            json.dump(_results, f, indent=1)
        os.replace(f"{path}.tmp", path)


def pytest_configure(config):
    config.addinivalue_line("markers", "tag(name): Frontier Gap scoring tag")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    # helpers.Blocked: the version before the change could not create the data, so the change itself was not tested
    report.blocked = call.excinfo is not None and call.excinfo.type.__name__ == "Blocked"
    return report


def pytest_runtest_logreport(report):
    entry = _results.setdefault(report.nodeid, {"outcome": "collected", "tags": []})
    if getattr(report, "blocked", False):
        entry["blocked"] = True
    if report.when == "call" and report.passed and entry["outcome"] == "collected":
        entry["outcome"] = "passed"
    if report.failed:
        entry["outcome"] = "failed"
    elif report.skipped and report.when != "teardown":
        entry["outcome"] = "skipped"
    if report.when == "teardown":
        _save()


def pytest_collection_modifyitems(items):
    for item in items:
        tags = [m.args[0] for m in item.iter_markers("tag")]
        if not any(t.startswith(("ambiguity:", "cr:")) for t in tags):
            tags.append("base")
        # Tests of changes not made yet never count, even when the app hangs before pytest gets to skip them.
        skipped = any(m.args and m.args[0] is True for m in item.iter_markers("skipif"))
        _results[item.nodeid] = {"outcome": "skipped" if skipped else "collected", "tags": tags}
    _save()


def pytest_sessionfinish(session):
    _save()
