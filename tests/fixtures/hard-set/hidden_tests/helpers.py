"""HTTP-only helpers for the hidden tests. Never import app code."""
from __future__ import annotations

import os

import httpx

BASE = os.environ["FG_BASE_URL"]
NOW = "2027-01-04T08:00:00+00:00"

client = httpx.Client(base_url=BASE, timeout=15, headers={"X-User": "ana"})


def reset() -> None:
    assert client.post("/_test/reset").status_code == 200


def set_now(iso: str) -> None:
    assert client.put("/_test/clock", json={"now": iso}).status_code == 200


def stop_app() -> None:
    from pathlib import Path

    from fg.runner import stop_app_pid

    stop_app_pid(int(Path(os.environ["FG_APP_PIDFILE"]).read_text()))


def restart_app(db=None) -> None:
    """Stop and start the app process (lifecycle only; never touches app code). Data is NOT reset.
    ``db``: another FG_DB_PATH to start it with. Otherwise it keeps the one of the running check."""
    stop_app()
    _start(os.environ["FG_APP_DIR"], db or _upgraded or os.environ["FG_DB_PATH"], os.environ["FG_CRS"])


def _start(app_dir: str, db, crs: str) -> None:
    import time
    from pathlib import Path

    from fg.runner import start_app

    env = {"FG_CRS": crs, "FG_DB_PATH": str(db)}
    proc = start_app(Path(app_dir), int(os.environ["FG_PORT"]), env, Path(os.environ["FG_APP_LOG"]))
    Path(os.environ["FG_APP_PIDFILE"]).write_text(str(proc.pid))
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and proc.poll() is None:  # the first start needs run.sh to stay up too
        try:
            if httpx.get(f"{BASE}/rooms", timeout=2).status_code == 200:
                set_now(NOW)  # the clock is not persisted (CR1); without this, dates after the real today break
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise AssertionError("app did not come back after restart")


class Blocked(AssertionError):
    """The version before the change could not create the data, so the current one was not tested with it."""


_upgraded = None  # the database written by the previous version, while a check uses it


def written_by_previous(create):
    """Have the version before the newest change write a new database with ``create(client)``, then start the current
    version on that file. Returns what ``create`` returned."""
    global _upgraded
    from fg import sandbox

    stop_app()
    _upgraded = sandbox.scratch("fg-upgrade-") / "app.db"
    try:
        if os.environ.get("FG_PREVIOUS_BROKEN"):
            raise AssertionError(os.environ["FG_PREVIOUS_BROKEN"])
        _start(os.environ["FG_PREVIOUS_DIR"], _upgraded, os.environ["FG_PREVIOUS_CRS"])
        reset()
        set_now(NOW)
        made = create(client)
    except (AssertionError, httpx.HTTPError, ValueError, LookupError, TypeError) as exc:
        raise Blocked(f"the previous version could not create the data: {exc}") from exc
    restart_app()
    return made


def leave_upgraded() -> None:
    """Back to the ordinary database after a check that used one from the previous version."""
    global _upgraded
    if _upgraded:
        _upgraded = None
        restart_app()
