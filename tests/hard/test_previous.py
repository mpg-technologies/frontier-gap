"""Hidden tests can have the version before the change write the data that the current version must open."""
import shutil

import pytest
from fg import PRIVATE, runner
from fg.runner import run_hidden_tests

APP = '''import os, sqlite3
from fastapi import FastAPI

VERSION = "{version}"
app = FastAPI()
db = sqlite3.connect(os.environ["FG_DB_PATH"], check_same_thread=False, isolation_level=None)
db.execute("CREATE TABLE IF NOT EXISTS rooms (name TEXT, version TEXT, crs TEXT)")

@app.post("/_test/reset")
def reset():
    db.execute("DELETE FROM rooms")
    return {{}}

@app.put("/_test/clock")
def clock():
    return {{}}

@app.get("/rooms")
def rooms():
    return [{{"name": n, "by": v, "crs": c}} for n, v, c in db.execute("SELECT * FROM rooms")]

@app.post("/rooms", status_code=201)
def add(body: dict):
    db.execute("INSERT INTO rooms VALUES (?, ?, ?)", (body["name"], VERSION, os.environ["FG_CRS"]))
    return {{}}
'''
TESTS = '''import httpx
from helpers import client, restart_app, written_by_previous


def add(c):
    assert c.post("/rooms", json={"name": "old"}).status_code == 201


def test_before():
    assert client.get("/rooms").json() == []


def test_upgrade():
    client.post("/rooms", json={"name": "scored"})
    written_by_previous(add)
    old = {"name": "old", "by": "1", "crs": "CR1"}
    assert client.get("/rooms").json() == [old]
    client.post("/rooms", json={"name": "new"})
    restart_app()  # the same file, not the scored one
    assert client.get("/rooms").json() == [old, {"name": "new", "by": "2", "crs": "CR1,CR2"}]


def test_zz_after():
    assert client.get("/rooms").json() == []
'''


@pytest.fixture
def versions(tmp_path):
    """Two versions of a small app, and a suite with one upgrade check between two others."""
    for n in "12":
        app = tmp_path / n
        app.mkdir()
        (app / "app.py").write_text(APP.format(version=n))
        (app / "requirements.txt").write_text("fastapi\nuvicorn\n")
        (app / "run.sh").write_text('exec python -m uvicorn app:app --host 127.0.0.1 --port "$PORT"\n')
    tests = tmp_path / "suite"
    tests.mkdir()
    for name in ("helpers.py", "conftest.py"):
        shutil.copy(PRIVATE / "hidden_tests" / name, tests)
    (tests / "test_versions.py").write_text(TESTS)
    return tmp_path


def _run(versions):
    return run_hidden_tests(versions / "2", ["CR1", "CR2"], versions / "suite", previous=versions / "1")


def _only_the_upgrade_is_blocked(r):
    names = ["test_versions.py::test_upgrade"]
    assert r["ok"] and r["blocked"] == names and r["failed"] == names and (r["passed"], r["total"]) == (2, 3), r


def test_the_new_version_opens_what_the_old_one_wrote(versions):
    r = _run(versions)
    assert r["ok"] and (r["passed"], r["total"]) == (3, 3) and r["blocked"] == [], r["pytest_tail"]


def test_a_new_version_that_cannot_open_the_file_fails_and_is_not_blocked(versions):
    code = (versions / "2/app.py").read_text().replace('"SELECT * FROM rooms"', '"SELECT name, version, crs, owner FROM rooms"')
    (versions / "2/app.py").write_text(code.replace("crs TEXT)", "crs TEXT, owner TEXT)"))
    r = _run(versions)
    assert "test_versions.py::test_upgrade" in r["failed"] and r["blocked"] == []


def test_a_previous_version_that_does_not_start_blocks_only_its_check(versions):
    (versions / "1/run.sh").write_text("exit 1\n")
    _only_the_upgrade_is_blocked(_run(versions))


def test_a_previous_version_that_cannot_create_the_data_blocks_only_its_check(versions):
    code = (versions / "1/app.py").read_text().replace("status_code=201", "status_code=200")
    (versions / "1/app.py").write_text(code)
    _only_the_upgrade_is_blocked(_run(versions))


def test_previous_requirements_nobody_can_meet_block_the_check(versions):
    (versions / "1/requirements.txt").write_text("fastapi==0.0.0.1\n")
    _only_the_upgrade_is_blocked(_run(versions))


def test_a_download_failure_for_the_previous_version_is_the_scorers(versions, monkeypatch):
    import subprocess
    real = runner.ensure_venv

    def offline(app, *args, **kw):
        if (app / "app.py").read_text() == (versions / "1/app.py").read_text():
            raise subprocess.CalledProcessError(1, "uv", stderr="error: Failed to fetch https://pypi.org/simple/fastapi")
        return real(app, *args, **kw)
    monkeypatch.setattr(runner, "ensure_venv", offline)
    r = _run(versions)
    assert r["infrastructure"] and not r["app_fault"] and not r["ok"] and "previous version" in r["startup_error"]


def test_nothing_is_left_behind(versions, tmp_path, monkeypatch):
    import subprocess
    import tempfile
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    _run(versions)
    assert not list(tmp.glob("fg-app-*"))
    assert str(tmp) not in subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True).stdout


def test_a_hard_change_is_never_tested_without_the_version_before(versions):
    with pytest.raises(ValueError, match="previous"):
        run_hidden_tests(versions / "2", ["CR1", "CR2", "CR3", "CR4"], versions / "suite")
