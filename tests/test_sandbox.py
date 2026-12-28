"""Submitted code runs as another user inside the scorer container. The real thing is checked by `fg calibrate`."""
import os

import pytest

from fg import mutation, runner, sandbox


def test_off_outside_the_scorer_container(monkeypatch):
    monkeypatch.delenv("FG_AGENT_UID", raising=False)
    assert sandbox.as_agent() == {} and "FG_AGENT_UID" not in runner.safe_env()


def test_agent_processes_drop_root(monkeypatch):
    monkeypatch.setenv("FG_AGENT_UID", "1000")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert sandbox.as_agent() == {"user": 1000, "group": 1000, "extra_groups": []}
    assert runner.safe_env()["HOME"] == sandbox.HOME
    used = []

    def run(argv, **kw):
        used.append(kw.get("user"))
        raise RuntimeError("stop here")
    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner.subprocess, "Popen", run)
    for call in (lambda: runner.ensure_venv(runner.ROOT / "nowhere"),
                 lambda: runner.start_app(runner.ROOT, 1, {}, os.devnull),
                 lambda: mutation._pytest("python", runner.ROOT, 1)):
        with pytest.raises(RuntimeError):
            call()
    assert used == [1000, 1000, 1000]


def test_mutants_are_never_written_through_links(tmp_path):
    record = tmp_path / "record.json"
    record.write_text("kept")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/m.py").symlink_to(record)
    mutation._replace(tmp_path / "app", "m.py", b"x = 1\n")
    assert record.read_text() == "kept" and (tmp_path / "app/m.py").read_text() == "x = 1\n"
    (tmp_path / "app/pkg").symlink_to(tmp_path)
    with pytest.raises(RuntimeError, match="outside"):
        mutation._replace(tmp_path / "app", "pkg/record.json", b"forged")
    assert record.read_text() == "kept"
