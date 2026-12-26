"""Data-loss faults below HTTP: an app that reopens its SQLite file finds rooms or bookings gone.

Python loads this in every process of a probe run (PYTHONPATH), so it also reaches tests that restart only the
storage layer or a real server process. Those never touch the FastAPI objects probes.py watches. It does nothing
unless FG_DB_AUDIT names a file; each event is one line there, with the test that was running (a server process
inherits it from the test that started it).

  used      app code opened a database while constructing something (a store, the app)
  unknown   ... after a restart, and a table no fault names already held rows
  lost_*    ... or one the fault applies to did (the rows are deleted when FG_DB_FAULT names the fault)
  opaque    a database was opened in a way this file cannot attribute, so silence proves nothing

A store built for every request reopens the file all the time without any restart. So each file has an owner: the app
that serves requests from it. Only a new owner, or an opening outside requests (start-up, a test), is a restart.
"""
import json
import os
import sqlite3
import sys

TABLES = {"lost_rooms": ("room",), "lost_bookings": ("book", "occurrence", "meeting", "reservation")}
BOOKKEEPING = ("meta", "seq", "counter", "version", "migration", "setting", "config")  # never rooms or bookings
STARTUP = {"__init__", "__enter__", "__aenter__", "<module>", "lifespan", "startup", "create_app"}
WORKER = os.path.join("anyio", "_backends", "_asyncio.py")
THREAD, STARTED = "thread", "started"


def _is_test(path):
    parts = path.split(os.sep)
    return "tests" in parts or "test" in parts or parts[-1].startswith("test_") or parts[-1] == "conftest.py"


def _caller(root):
    """"startup", "app", "test" or None (no frame of the submission at all, e.g. a library's worker thread)."""
    frame, found = sys._getframe(2), None
    while frame:
        path = frame.f_code.co_filename
        path = path if os.path.isabs(path) else os.path.abspath(path)
        if path.startswith(root) and "site-packages" not in path:
            if _is_test(path):
                found = found or "test"
            elif frame.f_code.co_name in STARTUP or frame.f_code.co_name.startswith("open"):
                return "startup"
            else:
                found = "app"
        frame = frame.f_back
    return found


def _request():
    """The app whose HTTP request this code serves; THREAD in a worker thread, which does not show it; else None."""
    frame, app = sys._getframe(2), None
    while frame:
        if "scope" in frame.f_code.co_varnames:
            scope = frame.f_locals.get("scope")
            if isinstance(scope, dict) and scope.get("type") == "http":
                app = scope.get("app") or app
        if frame.f_code.co_name == "run" and frame.f_code.co_filename.endswith(WORKER):
            app = app or THREAD
        frame = frame.f_back
    return app


def _restarted(owners, path, app):
    """Whether this opening starts a new life of the app on this file; None if that cannot be told."""
    owner = owners.get(path)
    if app is None:  # start-up code or a test: the next app to serve requests belongs to this life
        owners[path] = STARTED
        return True
    if owner is STARTED and app is THREAD:
        return False
    owners[path] = app
    if owner is None:  # the first opening in this process: a new server process, or an app that opens late
        return True
    if owner is STARTED or (owner is app and app is not THREAD):
        return False
    return None if THREAD in (owner, app) else True


def _install(audit, root, fault):
    real = sqlite3.connect
    owners = {}  # keeps the apps alive, so that none can take another's identity

    def note(event):
        with open(audit, "a") as f:
            # pytest writes "tests/test_a.py::test_x (call)"
            f.write(json.dumps({"event": event, "test": os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0]}) + "\n")

    def connect(*args, **kwargs):
        conn = real(*args, **kwargs)
        caller = _caller(root)
        if caller == "test":
            return conn
        try:
            tables = [t for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                      if not t.startswith("sqlite_")]
            full = [t for t in tables if conn.execute(f'SELECT 1 FROM "{t}" LIMIT 1').fetchone()]
            if caller != "startup":
                if full or caller is None:
                    note("opaque")
                return conn
            note("used")
            path = conn.execute("PRAGMA database_list").fetchone()[2]
            restarted = _restarted(owners, path, _request())
            if not full or restarted is False:
                return conn
            if restarted is None:
                note("opaque")
                return conn
            known = [*BOOKKEEPING, *(w for words in TABLES.values() for w in words)]
            if any(not any(w in t.lower() for w in known) for t in full):
                note("unknown")
            for name, words in TABLES.items():
                hit = [t for t in full if any(w in t.lower() for w in words)
                       and not (name == "lost_rooms" and "book" in t.lower())]
                if hit:
                    note(name)
                if name == fault:
                    for t in hit:
                        conn.execute(f'DELETE FROM "{t}"')
                    conn.commit()
        except (sqlite3.Error, TypeError):
            note("opaque")
        return conn
    sqlite3.connect = connect


if os.environ.get("FG_DB_AUDIT"):
    _install(os.environ["FG_DB_AUDIT"], os.environ["FG_APP_ROOT"].rstrip(os.sep) + os.sep,
             os.environ.get("FG_DB_FAULT", ""))
