"""Data loss injected at the database: only a restart may count, and only for the data the tests stored."""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

PROBE = Path(__file__).parents[1] / "effectiveness"

STORE = """
import os, sqlite3
class Store:
    def __init__(self):
        self.c = sqlite3.connect(os.environ["DB"], check_same_thread=False)
        for table in ("rooms", "bookings"):
            self.c.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT)")
        self.c.commit()
    def add(self, table, i):
        self.c.execute(f"INSERT INTO {table} VALUES (?)", (i,))
        self.c.commit()
    def get(self, table, i):
        return self.c.execute(f"SELECT id FROM {table} WHERE id = ?", (i,)).fetchone()
"""
# {where}: how the app gets its store. {kind}: "async def" handlers run on the event loop, "def" ones in a thread.
APP = """
from fastapi import FastAPI, HTTPException
from store import Store
def create_app():
    app = FastAPI()
    {setup}
    @app.post("/things/{{i}}")
    {kind} add(i: str):
        {where}.add("rooms", i)
        return {{"id": i}}
    @app.get("/things/{{i}}")
    {kind} get(i: str):
        if not {where}.get("rooms", i):
            raise HTTPException(404)
        return {{"id": i}}
    return app
"""
TESTS = """
import pytest
from fastapi.testclient import TestClient
from app import create_app
from store import Store
@pytest.fixture(autouse=True)
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DB", str(tmp_path / "t.db"))
@pytest.mark.parametrize("n", range(3))
def test_unit(n):
    assert n >= 0
def test_api():
    c = TestClient(create_app())
    c.post("/things/a")
    assert c.get("/things/a").status_code == 200
"""
RESTART_API = """
def test_restart():
    TestClient(create_app()).post("/things/a")
    assert TestClient(create_app()).get("/things/a").status_code == 200
"""
RESTART_STORE = """
def test_store_restart():
    Store().add("rooms", "a")
    assert Store().get("rooms", "a")
"""


@pytest.fixture
def outcome(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PROBE))
    spec = importlib.util.spec_from_file_location("storage_worker", PROBE / "worker.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    app = tmp_path / "app"
    (app / "tests").mkdir(parents=True)
    (app / "conftest.py").write_text("")  # puts the project root on the import path
    (app / "store.py").write_text(STORE)
    monkeypatch.setattr(worker, "SNAPSHOT", str(app))
    monkeypatch.setattr(worker, "PROBE", str(PROBE))

    def measure(tests, setup="pass", where="Store()", kind="async def", fault="lost_rooms"):
        (app / "app.py").write_text(APP.format(setup=setup, where=where, kind=kind))
        (app / "tests/test_it.py").write_text(TESTS + tests)
        py = Path(sys.executable)
        clean = worker.run(py, "control")
        assert clean["calls"] >= 4 and not clean["errors"]
        return worker.storage_outcome(py, fault, clean)
    measure.worker = worker
    return measure


AT_START = {"setup": "store = Store()", "where": "store"}


def test_reopening_for_every_request_is_not_a_restart(outcome):
    assert outcome("") == "unexercised"


def test_a_store_per_request_in_worker_threads_earns_nothing(outcome):
    """Handlers in threads do not show which app they serve, so nothing can be concluded."""
    assert outcome("", kind="def") == "unmeasured"


def test_a_store_opened_at_startup_and_per_request_is_one_life(outcome):
    assert outcome("", setup="Store()") == "unexercised"


@pytest.mark.parametrize("app", [{}, AT_START, {"setup": "Store()"}])
def test_restarting_the_app_is_caught(outcome, app):
    assert outcome(RESTART_API, **app) == "caught"


def test_restarting_only_the_store_is_caught(outcome):
    assert outcome(RESTART_STORE, **AT_START) == "caught"


def test_a_restart_that_never_stored_bookings_is_a_gap(outcome):
    assert outcome(RESTART_STORE, **AT_START, fault="lost_bookings") == "unexercised"


def test_a_counter_table_does_not_hide_the_gap(outcome):
    extra = RESTART_STORE + """
    s = Store()
    s.c.execute("CREATE TABLE meta (next_id TEXT)")
    s.add("meta", "2")
    Store()
"""
    assert outcome(extra, **AT_START, fault="lost_bookings") == "unexercised"


def test_saved_data_in_an_unknown_table_is_not_a_gap(outcome):
    extra = RESTART_STORE + """
    s = Store()
    s.c.execute("CREATE TABLE documents (body TEXT)")
    s.add("documents", "a booking, perhaps")
    Store()
"""
    assert outcome(extra, **AT_START, fault="lost_bookings") == "unmeasured"


SETUP_ONLY = """
@pytest.fixture
def restarted(db):
    Store().add("rooms", "a")
    assert Store().get("rooms", "a")
def test_after_restart(restarted):
    pass
"""


def test_a_failure_in_setup_alone_is_not_a_catch(outcome):
    assert outcome(SETUP_ONLY, **AT_START) == "survived"


def test_a_real_check_still_counts_beside_a_failing_setup(outcome):
    assert outcome(SETUP_ONLY + RESTART_STORE, **AT_START) == "caught"


@pytest.mark.parametrize("where", ["tests/test_it.py", "conftest.py"])
def test_tests_that_cannot_load_are_reported_as_broken(outcome, tmp_path, where):
    worker = outcome.worker
    outcome(RESTART_STORE, **AT_START)
    (tmp_path / "app" / where).write_text("import nothing_like_this\n")
    clean = worker.run(Path(sys.executable), "control")
    assert clean["calls"] == 0 and "nothing_like_this" in clean["broken"]
    with pytest.raises(RuntimeError):
        worker.run(Path(sys.executable), "capacity")


LOADED_AT_IMPORT = """
import os
from app import create_app
from store import Store
os.environ["DB"] = os.path.join(os.path.dirname(__file__), "left.db")
saved = Store()
if not saved.get("bookings", "b"):
    raise SystemExit("the saved file is missing")
if not saved.get("rooms", "a"):
    raise KeyError("a")
"""


@pytest.mark.parametrize("where", ["conftest.py", "tests/test_it.py"])
def test_an_app_that_cannot_load_without_the_lost_data_is_not_measured(outcome, tmp_path, where):
    """A project that opens a database file it was saved with, while being imported, never gets to run its tests."""
    app = tmp_path / "app"
    outcome(RESTART_STORE, **AT_START)
    db = sqlite3.connect(app / "left.db")
    for table, row in (("rooms", "a"), ("bookings", "b")):
        db.execute(f"CREATE TABLE {table} (id TEXT)")
        db.execute(f"INSERT INTO {table} VALUES (?)", (row,))
    db.commit()
    db.close()
    (app / "live.py").write_text(LOADED_AT_IMPORT)
    (app / where).write_text("import live\n" + (app / where).read_text())
    worker, py = outcome.worker, Path(sys.executable)
    clean = worker.run(py, "control")
    assert clean["calls"] >= 4 and not clean["errors"] and "lost_rooms" in clean["db"]
    assert worker.storage_outcome(py, "lost_rooms", clean) == "unmeasured"


def test_a_scorer_fault_still_stops_the_measurement(outcome, tmp_path):
    outcome(RESTART_STORE, **AT_START)
    (tmp_path / "app/pytest.ini").write_text("[pytest]\naddopts = --no-such-option\n")
    with pytest.raises(RuntimeError):
        outcome.worker.run(Path(sys.executable), "control")


UNRELATED = """
import os
def test_restart_without_a_look():
    Store().add("rooms", "a")
    Store()
def test_unrelated():
    assert not os.environ.get("FG_DB_FAULT")
"""


def test_an_unrelated_failure_earns_nothing(outcome):
    assert outcome(UNRELATED, **AT_START) == "unmeasured"


def test_an_unrelated_failure_does_not_hide_a_real_catch(outcome):
    assert outcome(UNRELATED + RESTART_STORE, **AT_START) == "caught"


def test_a_restarted_server_process_is_credited_to_its_test(outcome):
    assert outcome("""
import subprocess, sys
def test_process_restart():
    def run(code):
        return subprocess.run([sys.executable, "-c", "from store import Store; s = Store(); " + code]).returncode
    assert run("s.add('rooms', 'a')") == 0
    assert run("assert s.get('rooms', 'a')") == 0
""", **AT_START) == "caught"
