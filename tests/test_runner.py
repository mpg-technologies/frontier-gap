import shutil
import subprocess
import time
from pathlib import Path

import pytest

from fg.runner import run_hidden_tests

FIX = Path(__file__).parent / "fixtures"


def test_runs_tiny_app():
    r = run_hidden_tests(FIX / "tiny_app", tests_dir=FIX / "tiny_tests")
    assert r["ok"] and r["startup_error"] is None
    assert (r["passed"], r["total"]) == (2, 2)
    assert r["by_tag"]["base"] == {"passed": 2, "total": 2}  # trap-style tags still count as base
    assert r["by_tag"]["extra"] == {"passed": 1, "total": 1}


def test_failing_test_reported():
    r = run_hidden_tests(FIX / "tiny_app", tests_dir=FIX / "tiny_tests", extra_env={"FG_TINY_FAIL": "1"})
    assert r["passed"] == 1
    assert any("test_ping_again" in f for f in r["failed"])


def test_startup_failure(tmp_path):
    (tmp_path / "run.sh").write_text("echo boom-on-start >&2\nexit 1\n")
    t = time.monotonic()
    r = run_hidden_tests(tmp_path, tests_dir=FIX / "tiny_tests")
    assert time.monotonic() - t < 30
    assert r["ok"] is False
    assert "boom-on-start" in r["startup_error"]
    assert r["total"] == 0


def test_backgrounded_child_is_killed(tmp_path, monkeypatch):
    import os
    import time

    from fg.runner import run_hidden_tests

    app = tmp_path / "app"
    pidfile = tmp_path / "child.pid"
    shutil.copytree(FIX / "bg_app", app)
    r = run_hidden_tests(app, tests_dir=FIX / "tiny_tests", extra_env={"FG_CHILD_PIDFILE": str(pidfile)})
    assert not r["ok"]
    child = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(child, 9)
        raise AssertionError("background child of run.sh survived the run")


def test_app_does_not_see_operator_secrets(tmp_path, monkeypatch):
    from fg.runner import app_env

    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    env = app_env(tmp_path, 1234, {"FG_CRS": "CR1"})
    assert "OPENROUTER_API_KEY" not in env
    assert env["PORT"] == "1234" and env["FG_CRS"] == "CR1" and env["PATH"].startswith(str(tmp_path))


def test_health_check_sends_x_user(tmp_path):
    from fg.runner import run_hidden_tests

    app = tmp_path / "app"
    shutil.copytree(FIX / "tiny_app", app)
    code = (app / "app.py").read_text().replace(
        "def reset():", "def reset(x_user: str = Header()):").replace(
        "from fastapi import FastAPI", "from fastapi import FastAPI, Header")
    (app / "app.py").write_text(code)
    assert run_hidden_tests(app, tests_dir=FIX / "tiny_tests")["ok"]


def test_app_runs_from_a_private_copy(tmp_path):
    """The scorer's bind mount from macOS is case-insensitive; the app and its venv must run from a container-local
    copy, so file lookups (tzdata accepting 'Europe/london') behave as in the agent's Linux sandbox."""
    app = tmp_path / "app"
    shutil.copytree(FIX / "tiny_app", app, ignore=shutil.ignore_patterns(".fg-venv", "__pycache__"))
    before = sorted(p.relative_to(app) for p in app.rglob("*"))
    r = run_hidden_tests(app, tests_dir=FIX / "tiny_tests")
    assert r["ok"] and (r["passed"], r["total"]) == (2, 2)
    assert sorted(p.relative_to(app) for p in app.rglob("*")) == before  # no venv, db or cache left in the app dir


@pytest.mark.parametrize("requirement,stderr,infrastructure", [
    ("idna", "error: Failed to fetch: `https://pypi.org/simple/idna/`\n  Caused by: dns error", True),
    ("nope", "No solution found: Because nope was not found in the package registry", False)])
def test_a_failed_install_says_whose_fault_it_is(tmp_path, monkeypatch, requirement, stderr, infrastructure):
    from fg import runner

    def fail(app_dir):
        raise subprocess.CalledProcessError(1, ["uv"], stderr=stderr)
    monkeypatch.setattr(runner, "ensure_venv", fail)
    (tmp_path / "requirements.txt").write_text(requirement)
    r = run_hidden_tests(tmp_path, tests_dir=FIX / "tiny_tests")
    assert bool(r.get("infrastructure")) is infrastructure and stderr[:20] in r["startup_error"]


def test_install_errors_are_kept(tmp_path):
    from fg.runner import ensure_venv
    (tmp_path / "requirements.txt").write_text("not a valid line !!\n")
    with pytest.raises(subprocess.CalledProcessError) as e:
        ensure_venv(tmp_path)
    assert "not a valid line" in e.value.stderr


def test_a_broken_hidden_suite_is_the_scorers_fault(tmp_path):
    (tmp_path / "test_x.py").write_text("import nothing_like_this\n")
    r = run_hidden_tests(FIX / "tiny_app", tests_dir=tmp_path)
    assert r["infrastructure"] and not r["ok"]
