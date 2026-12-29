"""Which hidden tests are in use, and what follows from that."""
import json
import os
import shutil
import subprocess
import sys

import pytest
import yaml

import fg
from fg import changes
from fg.cli import main
from fg.eval import scorer
from test_scoring import _meta, run  # noqa: F401

ASK = "import fg, json; from fg import changes; print(json.dumps([str(fg.PRIVATE), changes.CRS, changes.SET['task_version']]))"


def _use(folder, **env):
    """What a fresh process in this copy of the project would use."""
    clean = {k: v for k, v in os.environ.items() if k != "FG_PRIVATE_KIT"}
    return json.loads(subprocess.run([sys.executable, "-c", ASK], cwd=folder, env={**clean, **env}, capture_output=True,
                                     text=True, check=True).stdout)


def _set(folder, **data):
    (folder / "hidden_tests").mkdir(parents=True)
    (folder / "set.yaml").write_text(yaml.safe_dump(data))
    return folder.resolve()


def test_local_tests_take_the_place_of_the_public_ones(tmp_path):
    shutil.copytree(fg.ROOT / "fg", tmp_path / "fg", ignore=shutil.ignore_patterns("__pycache__"))
    root, five = tmp_path.resolve(), ["CR1", "CR2", "CR3", "CR4", "CR5"]
    assert _use(tmp_path) == [f"{root}/kit/private", five, 2]
    (tmp_path / "kit/local").mkdir(parents=True)  # empty: not a set of tests
    assert _use(tmp_path) == [f"{root}/kit/private", five, 2]
    (tmp_path / "kit/local").rmdir()
    local = _set(tmp_path / "kit/local", task_version=7, changes=["CR1", "CR2"])
    assert _use(tmp_path) == [str(local), ["CR1", "CR2"], 7]
    named = _set(tmp_path / "elsewhere", task_version=8, changes=["CR1"])
    assert _use(tmp_path, FG_PRIVATE_KIT=str(named)) == [str(named), ["CR1"], 8]


def test_git_ignores_local_tests():
    r = subprocess.run(["git", "check-ignore", "kit/local", "kit/local/hidden_tests/test_x.py"], cwd=fg.ROOT, capture_output=True, text=True)
    assert len(r.stdout.split()) == 2


@pytest.mark.parametrize("data", [
    {}, {"task_version": 3}, {"task_version": 3, "changes": []}, {"task_version": 3, "changes": ["CR1", "CR1"]},
    {"task_version": 3, "changes": ["../x"]}, {"task_version": 3, "changes": ["CR1"], "hrad": []},
    {"task_version": 3, "changes": ["CR1", "CR2"], "hard": ["CR3"]},
    {"task_version": 3, "changes": ["CR1", "CR2"], "hard": ["CR1"]},  # there is no change before it
    {"task_version": 3, "changes": ["CR1"], "scores": [2]}])
def test_a_faulty_set_is_refused(tmp_path, data):
    (tmp_path / "set.yaml").write_text(yaml.safe_dump(data))
    with pytest.raises(changes.SetError, match="set.yaml"):
        changes.read_set(tmp_path)


@pytest.mark.parametrize("where", ["kit/private", "elsewhere"])
def test_every_scorer_container_is_told_which_tests_to_use(tmp_path, monkeypatch, where):
    """Also for kit/private: the container sees the whole kit, and would choose kit/local if there is one."""
    from fg import calibrate, evidence
    tests, ran = tmp_path / where, []
    for module in (fg, evidence, calibrate):
        monkeypatch.setattr(module, "PRIVATE", tests)
    ok = {"ok": True, "app_fault": False}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, json.dumps(ok), ""))
    monkeypatch.setattr(evidence, "package_args", lambda *a, **kw: [])
    evidence._replay_one(tmp_path, 1, "image", None, None, "x/1")
    calibrate._run(None, tmp_path, calibrate.KIT_MOUNTS, ["python"])
    for argv in (scorer.podman_argv(["test"], tmp_path, fg.ROOT, None), *ran):
        assert f"{tests}:/kit/tests-kit:ro" in argv and "FG_PRIVATE_KIT=/kit/tests-kit" in argv
    assert len(ran) == 2


def test_runs_of_other_tests_are_named_and_refused(run, capsys):  # noqa: F811
    from fg.run_artifacts import OtherTask, require_scored
    for version in changes.SET["scores"]:
        _meta(run, task_version=version)
        require_scored(run)
    _meta(run, task_version=4)
    with pytest.raises(OtherTask, match="task version 4, but the tests in use score task version 1 and 2"):
        require_scored(run)
    (run / "workspace").mkdir()
    for args in (["score", str(run)], ["score", str(run), "--profile", "legacy"], ["evidence", str(run)]):
        assert main(args) == 2 and "task version 4" in capsys.readouterr().err, args
    numbered = run.parent / "runs/x/1"
    numbered.parent.mkdir(parents=True)
    run.rename(numbered)
    (numbered / "state.json").write_text(json.dumps({"done": True}))
    assert main(["run-step", str(numbered), "score"]) == 2 and "task version 4" in capsys.readouterr().err
    assert main(["compare", str(run.parent / "runs"), "--historical"]) == 2
    assert "x/1 (version 4)" in capsys.readouterr().err


def test_there_is_no_pilot_without_hard_changes(capsys):
    assert main(["pilot", "--combos", "pi-deepseek-1214", "--yes"]) == 2
    assert "no hard changes" in capsys.readouterr().err


def test_only_a_run_of_this_task_goes_on(tmp_path):
    """Version 1 can be scored with these tests, but a session paid for now would mix two tasks in one run."""
    from fg.run_artifacts import OtherTask, require_current
    run_dir = tmp_path / "x/1"
    run_dir.mkdir(parents=True)
    require_current(run_dir)  # stopped before the first session
    for meta, match in (({"combo": "x"}, "version 1"), ({"task_version": 4}, "version 4"), ({}, None), ({"task_version": 2}, None)):
        (run_dir / "meta.yaml").write_text(yaml.safe_dump(meta))
        if match:
            with pytest.raises(OtherTask, match=match):
                require_current(run_dir)
        else:
            require_current(run_dir)
    (run_dir / "meta.yaml").unlink()  # its records are lost: anything that a session leaves behind is enough to refuse it
    for steps, done, folder in (({"design": {"status": "running", "loop": {"rounds": 1}}}, False, None), ({"build": {"status": "done"}}, False, None),
                                ({"design": {"status": "done"}}, False, None),
                                ({}, True, None), ({}, False, "work"), ({}, False, "sessions"), ({}, False, "workspace")):
        (run_dir / "state.json").write_text(json.dumps({"steps": steps, "done": done}))
        if folder:
            (run_dir / folder).mkdir()
        with pytest.raises(OtherTask, match="unknown task version"):
            require_current(run_dir)
        if folder:
            (run_dir / folder).rmdir()
    (run_dir / "state.json").write_text(json.dumps({"steps": {"design": {"status": "running"}}, "done": False}))
    require_current(run_dir)  # it stopped while the first session was being set up


def test_a_shared_comparison_names_no_test_or_fault():
    from fg.compare import shareable
    card = {"total": 1, "unmeasured": ["fault_a"], "blocked": {"CR2": ["test_b"]}, "stages": {"CR2": {"passed": 1, "blocked": ["test_b"]}}}
    assert shareable(card) == {"total": 1, "unmeasured": 1, "blocked": {"CR2": 1}, "stages": {"CR2": {"passed": 1, "blocked": 1}}}
    assert card["blocked"] == {"CR2": ["test_b"]}  # the scorecard keeps them
