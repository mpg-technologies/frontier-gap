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


@pytest.mark.parametrize("requirement,stderr,infrastructure,app_fault", [
    ("idna", "error: Failed to fetch: `https://pypi.org/simple/idna/`\n  Caused by: dns error", True, False),
    ("old", "No solution found: Because old has no usable wheels and building from source is disabled", False, False),
    ("x", "some error nobody has seen before", False, False),
    ("nope", "No solution found: Because nope was not found in the package registry", False, True)])
def test_a_failed_install_says_whose_fault_it_is(tmp_path, monkeypatch, requirement, stderr, infrastructure, app_fault):
    from fg import runner

    def fail(app_dir):
        raise subprocess.CalledProcessError(1, ["uv"], stderr=stderr)
    monkeypatch.setattr(runner, "ensure_venv", fail)
    (tmp_path / "requirements.txt").write_text(requirement)
    r = run_hidden_tests(tmp_path, tests_dir=FIX / "tiny_tests")
    assert bool(r.get("infrastructure")) is infrastructure and stderr[:20] in r["startup_error"]
    assert r["app_fault"] is app_fault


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


def _app(tmp_path, first_lines):
    app = tmp_path / "app"
    shutil.copytree(FIX / "tiny_app", app, ignore=shutil.ignore_patterns(".fg-venv", "__pycache__"))
    (app / "run.sh").write_text(first_lines + (app / "run.sh").read_text().replace("#!/usr/bin/env bash", ""))
    return app


def test_an_app_that_never_starts_is_the_apps_fault(tmp_path):
    starts = tmp_path / "starts"
    r = run_hidden_tests(_app(tmp_path, 'echo x >> "$STARTS"\nexit 1\n'), tests_dir=FIX / "tiny_tests",
                         extra_env={"STARTS": str(starts)})
    assert r["app_fault"] and not r["infrastructure"] and not r["ok"]
    assert starts.read_text().split() == ["x", "x"]  # one bad start alone never decides a score


def test_a_start_that_works_the_second_time_counts(tmp_path):
    app = _app(tmp_path, '[ -e "$MARK" ] || { touch "$MARK"; exit 1; }\n')
    r = run_hidden_tests(app, tests_dir=FIX / "tiny_tests", extra_env={"MARK": str(tmp_path / "mark")})
    assert r["ok"] and not r["app_fault"] and r["passed"] == 2


HANGS = """
import time
import pytest
def test_quick(): pass
@pytest.mark.tag("cr:CR1")
def test_hangs(): time.sleep(60)
def test_never_reached(): pass
"""


def test_tests_an_app_never_answers_are_failures_not_a_missing_result(tmp_path):
    (tmp_path / "test_x.py").write_text(HANGS)
    r = run_hidden_tests(FIX / "tiny_app", tests_dir=tmp_path, timeout_s=3)
    assert r["ok"] and r["timed_out"] and not r["infrastructure"]
    assert (r["passed"], r["total"], len(r["failed"])) == (1, 3, 2)
    assert r["by_tag"] == {"base": {"passed": 1, "total": 2}, "cr:CR1": {"passed": 0, "total": 1}}


def test_a_suite_that_hangs_before_any_test_is_the_scorers_fault(tmp_path):
    (tmp_path / "test_x.py").write_text("import time\ntime.sleep(60)\n")
    r = run_hidden_tests(FIX / "tiny_app", tests_dir=tmp_path, timeout_s=3)
    assert r["infrastructure"] and not r["app_fault"] and not r["ok"]


def _hanging_app(tmp_path):
    """It passes the health check, then never answers again."""
    app = _app(tmp_path, "")
    with open(app / "app.py", "a") as f:
        f.write("""

import asyncio
answered = []


@app.middleware("http")
async def hang(request, call_next):
    if answered:
        await asyncio.sleep(600)
    answered.append(1)
    return await call_next(request)
""")
    return app


def test_a_hanging_app_is_measured_only_on_the_changes_made_so_far(tmp_path):
    r = run_hidden_tests(_hanging_app(tmp_path), ["CR1"], timeout_s=6)  # the real hidden suite
    assert r["timed_out"] and r["ok"] and r["total"] == 91
    assert {t: n["total"] for t, n in r["by_tag"].items() if t.startswith("cr:")} == {"cr:CR1": 9}
