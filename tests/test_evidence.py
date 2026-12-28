import json
from types import SimpleNamespace

import pytest

from fg import evidence, tagplugin
from fg.runner import _summarise
from fg.scoring import score
from test_scoring import run  # noqa: F401


def stages():
    data = {}
    for n, name in enumerate(evidence.STAGES):
        ids = [f"{n}-a", f"{n}-b"]
        data[name] = {"features": ids, "outcomes": {ids[0]: "caught", ids[1]: "unexercised"},
                      "identity": {"commit": name, "probe": "one", "image": "abc"}}
    for earlier in evidence.STAGES[:-1]:
        for key in data[earlier]["features"]:
            data["CR5"]["outcomes"][key] = "survived"
    return data


def test_regression_and_new_faults_are_disjoint():
    data = stages()
    summary = evidence.summarize(data)
    assert summary["common_faults"] == 50
    assert summary["regression_tests"] == 0
    assert set(summary["maintenance_tests"].values()) == {50}
    data["CR5"]["outcomes"]["0-a"] = "timeout"
    with pytest.raises(ValueError):
        evidence.summarize(data)


def test_unmeasured_faults_are_left_out_not_counted_as_misses(run):
    data = stages()
    data["agent-build"]["outcomes"]["0-b"] = "unmeasured"
    data["CR1"]["outcomes"].update({"1-a": "unmeasured"})
    path = run / "test-evidence.json"
    path.write_text(json.dumps(evidence.summarize(data)))
    card = score(run)
    assert card["test_strength"]["common_faults"] == 100 and card["unmeasured"] == ["0-b", "1-a"]
    data["CR1"]["outcomes"]["1-b"] = "unmeasured"  # a whole stage: left out of the mean, and now too many
    assert evidence.summarize(data)["maintenance_tests"]["CR1"] is None
    path.write_text(json.dumps(evidence.summarize(data)))
    card = score(run)
    assert card["status"] == "incomplete" and card["total"] is None and "gap in the scorer" in card["reason"]


def test_too_few_regression_measurements_make_the_run_incomplete(run):
    data = stages()
    earlier = [n for s in evidence.STAGES[:-1] for n in data[s]["features"]]
    for i, n in enumerate(earlier[:3]):  # measured when introduced, not on the final code
        (run / "test-evidence.json").write_text(json.dumps(evidence.summarize(data)))
        assert score(run)["status"] == "scored", i
        data["CR5"]["outcomes"][n] = "unmeasured"
    (run / "test-evidence.json").write_text(json.dumps(evidence.summarize(data)))
    card = score(run)
    assert card["status"] == "incomplete" and "regression" in card["reason"]


def test_evidence_can_be_repaired_for_one_batch(tmp_path, monkeypatch):
    """The repaired run's saved scorecard stops saying incomplete, so its batch counts as scored."""
    for combo, n, batch, status in (("x", 1, "a", "incomplete"), ("x", 2, "a", "scored"), ("x", 3, "b", "incomplete")):
        d = tmp_path / combo / str(n)
        d.mkdir(parents=True)
        (d / "card.json").write_text('{"entry_bar": true}')
        (d / "state.json").write_text(json.dumps({"done": True, "batch": batch}))
        (d / "scorecard.json").write_text(json.dumps({"status": status}))
    done = []
    monkeypatch.setattr(evidence, "collect", lambda d, c: done.append(d.name) or {})
    monkeypatch.setattr("fg.scoring.score", lambda d: {"status": "scored", "new": True})
    assert evidence.batch(tmp_path, 1, name="a") == 0 and done == ["1", "2"]
    cards = [json.loads((tmp_path / "x" / n / "scorecard.json").read_text()) for n in "123"]
    assert cards == [{"status": "scored", "new": True}, {"status": "scored"}, {"status": "incomplete"}]


def test_measured_points_and_invalid_replay(run):
    path = run / "test-evidence.json"
    measured = evidence.summarize(stages())
    path.write_text(json.dumps(measured))
    assert score(run)["total"] == 92.7
    assert score(run, replay=True)["status"] == "incomplete"
    measured["common_faults"] = 100
    path.write_text(json.dumps(measured))
    assert score(run)["status"] == "incomplete"


def test_replay_preserves_original_and_checks_tags(run):
    (run / "test-evidence.json").write_text(json.dumps(evidence.summarize(stages())))
    folder = run / "acceptance-replay"
    folder.mkdir()
    totals = {}
    for stage, count in zip(evidence.CRS, (9, 8, 9, 7, 12)):
        h = json.loads((run / f"footprint-{stage}.json").read_text())["hidden"]
        totals[f"cr:{stage}"] = count
        for key, n in totals.items():
            h["by_tag"][key] = {"total": n, "passed": n}
        h.update(total=82 + sum(totals.values()), passed=82 + sum(totals.values()),
                 identity={"commit": stage, "suite": "current"})
        path = folder / f"{stage}.json"
        path.write_text(json.dumps(h))
    assert score(run, replay=True)["total"] == 92.7
    h["identity"]["commit"] = "other"
    path.write_text(json.dumps(h))
    assert score(run, replay=True)["status"] == "incomplete"
    assert score(run)["total"] == 92.7


def test_unexecuted_items_never_pass(monkeypatch):
    monkeypatch.setattr(tagplugin, "_results", {})
    tagplugin.pytest_collection_modifyitems([SimpleNamespace(nodeid="test", iter_markers=lambda name: [])])
    result = {"total": 0}
    _summarise(tagplugin._results, result)
    assert result["total"] == 0 and "incomplete" in result["startup_error"] and result["infrastructure"]


def test_stale_or_mixed_measurements_rejected(tmp_path, monkeypatch):
    data = stages()
    (tmp_path / "workspace/.git").mkdir(parents=True)
    refs = "\n".join(f"{key} refs/tags/{key}" for key in data)
    monkeypatch.setattr(evidence.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=refs))
    evidence.check_tags(tmp_path, data)
    data["CR2"]["identity"]["commit"] = "different"
    with pytest.raises(ValueError, match="stale"):
        evidence.check_tags(tmp_path, data)
    data["CR2"]["identity"]["probe"] = "other"
    with pytest.raises(ValueError, match="inconsistent"):
        evidence.summarize(data)


def _workspace(tmp_path):
    import subprocess
    ws = tmp_path / "run/workspace"
    ws.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "requirements.txt").write_text("fastapi==99.0\n")
    subprocess.run(["git", "add", "."], cwd=ws, check=True)
    subprocess.run([*git, "commit", "-qm", "x"], cwd=ws, check=True)
    for tag in evidence.STAGES:
        subprocess.run(["git", "tag", tag], cwd=ws, check=True)
    return tmp_path / "run"


def _podman(monkeypatch, result, returncode=1):
    real, seen = evidence.subprocess.run, []

    def fake(cmd, **kw):
        if cmd[0] != "podman":
            return real(cmd, **kw)
        seen.append(cmd)
        return SimpleNamespace(returncode=returncode, stdout=json.dumps(result), stderr="")
    monkeypatch.setattr(evidence.subprocess, "run", fake)
    monkeypatch.setattr(evidence, "_image_id", lambda c: "image-1")
    return seen


def test_a_broken_app_is_replayed_as_broken_not_as_an_error(tmp_path, monkeypatch):
    root = _workspace(tmp_path)
    monkeypatch.setattr(evidence, "package_args", lambda *a, **k: [])
    _podman(monkeypatch, {"ok": False, "app_fault": True, "infrastructure": False, "startup_error": "no start"})
    assert evidence.replay(root) == {"acceptance": "complete"}
    assert json.loads((root / "acceptance-replay/CR3.json").read_text())["app_fault"]


def test_a_scorer_fault_is_never_saved_as_a_replay(tmp_path, monkeypatch):
    root = _workspace(tmp_path)
    monkeypatch.setattr(evidence, "package_args", lambda *a, **k: [])
    _podman(monkeypatch, {"ok": False, "app_fault": False, "infrastructure": True, "startup_error": "no network"})
    with pytest.raises(RuntimeError, match="no network"):
        evidence.replay(root)
    assert [p.name for p in (root / "acceptance-replay").iterdir()] == ["PENDING"]


def test_impossible_requirements_count_against_the_project(tmp_path, monkeypatch):
    from fg.packages import RequirementsUnsatisfiable
    root = _workspace(tmp_path)

    def impossible(*a, **k):
        raise RequirementsUnsatisfiable("no version of fastapi==99.0")
    monkeypatch.setattr(evidence, "package_args", impossible)
    seen = _podman(monkeypatch, {"outcomes": {}, "features": [], "calls": 0, "errors": 0}, 0)
    evidence.replay(root)
    saved = json.loads((root / "acceptance-replay/CR1.json").read_text())
    assert saved["app_fault"] and "fastapi==99.0" in saved["startup_error"] and not seen
    evidence.measure(root, "CR1", "image-1", "probe")
    assert "FG_REQUIREMENTS_BROKEN=1" in seen[0]


def test_tests_that_cannot_load_need_a_broken_app_or_a_persons_decision(run):
    data = stages()
    data["CR3"].update(broken="ImportError: no module x", outcomes=dict.fromkeys(data["CR3"]["features"], "baseline_failed"))
    (run / "test-evidence.json").write_text(json.dumps(evidence.summarize(data)))
    card = score(run)
    assert card["status"] == "incomplete" and "CR3" in card["reason"] and "no module x" in card["reason"]
    (run / "review.yaml").write_text("own_tests_fail: the tests import a deleted module\n")
    assert score(run)["status"] == "scored"
    (run / "review.yaml").unlink()
    path = run / "footprint-CR3.json"
    f = json.loads(path.read_text())
    f["hidden"] = {"ok": False, "app_fault": True, "startup_error": "app did not become healthy", "by_tag": {}}
    path.write_text(json.dumps(f))
    assert score(run)["status"] == "scored"


def test_the_card_names_the_images_it_was_measured_with(run):
    import yaml
    (run / "test-evidence.json").write_text(json.dumps(evidence.summarize(stages())))
    path = run / "meta.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()),
                                    "scorer_images": {"score-build": "s:2", "CR1": "s:1"}}))
    card = score(run)
    assert card["images"] == {"evidence": "abc", "score-build": "s:2", "CR1": "s:1"}
    assert card["unrecorded_images"] == ["CR2", "CR3", "CR4", "CR5", "review-final"]


def test_only_fault_probes_need_the_scorers_test_tools(tmp_path, monkeypatch):
    root, asked = _workspace(tmp_path), []
    monkeypatch.setattr(evidence, "package_args", lambda *a, tools=True: asked.append(tools) or [])
    _podman(monkeypatch, {"ok": True, "app_fault": False, "outcomes": {}, "features": []}, 0)
    evidence.replay(root)
    assert asked == [False] * 5
    evidence.measure(root, "CR1", "image-1", "probe")
    assert asked[5:] == [True]


def _replayable(tmp_path, monkeypatch, result):
    """A finished run of batch b1 whose replay gives ``result``."""
    root = _workspace(tmp_path)
    (root / "state.json").write_text(json.dumps({"done": True, "batch": "b1"}))
    (root / "scorecard.json").write_text('{"status": "scored"}')
    monkeypatch.setattr(evidence, "package_args", lambda *a, **k: [])
    return root, _podman(monkeypatch, result, 0)


def _needs_scoring(root, tmp_path, monkeypatch):
    from fg import batches
    monkeypatch.setattr(batches, "_run_dirs", lambda d: [root])
    return batches.unscored(tmp_path, {"name": "b1", "combos": ["x"]}) == [root]


def test_an_interrupted_replay_needs_scoring_until_it_is_complete(tmp_path, monkeypatch):
    root, _ = _replayable(tmp_path, monkeypatch, {"ok": True, "app_fault": False})
    whole = evidence._replay_one

    def stop(app, i, *rest):
        if i == 3:
            raise KeyboardInterrupt
        return whole(app, i, *rest)
    monkeypatch.setattr(evidence, "_replay_one", stop)
    with pytest.raises(KeyboardInterrupt):
        evidence.replay(root)
    assert _needs_scoring(root, tmp_path, monkeypatch)
    monkeypatch.setattr(evidence, "_replay_one", whole)
    evidence.replay(root)
    assert not _needs_scoring(root, tmp_path, monkeypatch)
    evidence.replay(root)  # everything is saved: no marker is left behind
    assert not _needs_scoring(root, tmp_path, monkeypatch)


def _finished(tmp_path, n, card='{"entry_bar": true}', **files):
    d = tmp_path / "runs/x" / str(n)
    (d / "workspace").mkdir(parents=True)
    (d / "state.json").write_text('{"done": true, "batch": "b1"}')
    if card:
        (d / "card.json").write_text(card)
    for name, text in files.items():
        (d / f"{name}.yaml").write_text(text)
    return d


def test_a_run_a_person_rejected_is_not_measured(tmp_path, monkeypatch):
    good, bad = _finished(tmp_path, 1), _finished(tmp_path, 2, review="invalid: stopped by hand\n")
    seen = []
    monkeypatch.setattr(evidence, "collect", lambda d, c: seen.append(d) or {})
    assert evidence.batch(tmp_path / "runs", 1) == 0 and seen == [good]
    (good / "review.yaml").write_text("invalid: also stopped\n")
    assert evidence.batch(tmp_path / "runs", 1) == 0 and evidence.batch(tmp_path / "runs", 1, name="b1") == 0
    assert seen == [good]
    assert evidence.batch(bad, 1) == 0 and seen == [good]


def test_a_finished_run_without_any_card_is_measured_and_gets_one(tmp_path, monkeypatch):
    d = _finished(tmp_path, 1, card=None)
    monkeypatch.setattr("fg.score.score", lambda root: {"entry_bar": True})
    monkeypatch.setattr("fg.scoring.score", lambda root: {"status": "scored"})
    monkeypatch.setattr(evidence, "collect", lambda *a: {})
    assert evidence.batch(tmp_path / "runs", 1) == 0
    assert json.loads((d / "scorecard.json").read_text())["status"] == "scored"


def test_only_the_runs_of_this_batch_that_count_are_read(tmp_path, monkeypatch):
    """A damaged run that is rejected or belongs to another batch must not stop this one."""
    good = _finished(tmp_path, 1)
    bad = _finished(tmp_path, 2, card=None, review="invalid: damaged\n")
    other = _finished(tmp_path, 3, card=None)
    (other / "state.json").write_text('{"done": true, "batch": "b2"}')
    for d in (bad, other):
        (d / "tests.json").write_text("{broken")
    seen = []
    monkeypatch.setattr(evidence, "collect", lambda d, c: seen.append(d) or {})
    assert evidence.batch(tmp_path / "runs", 1, name="b1") == 0 and seen == [good]


def test_a_hard_change_is_replayed_beside_the_version_before(tmp_path, monkeypatch):
    from fg.packages import RequirementsUnsatisfiable
    asked = []

    def packages(app, *a, previous=False, **k):
        asked.append((app.name, previous))
        if previous and len(asked) > 2:
            raise RequirementsUnsatisfiable("no version of fastapi==99.0")
        return ["-e", "OLD=1"] if previous else []
    monkeypatch.setattr(evidence, "package_args", packages)
    seen = _podman(monkeypatch, {"ok": True, "app_fault": False}, 0)
    new, old = tmp_path / "new", tmp_path / "old"
    evidence._replay_one(new, 2, "image-1", None, None, "x", old)
    assert asked == [("new", False), ("old", True)] and seen[0][-2:] == ["--previous", "/previous"]
    assert f"{old.resolve()}:/previous:ro" in seen[0] and "OLD=1" in seen[0]
    evidence._replay_one(new, 2, "image-1", None, None, "x", old)
    assert any("FG_PREVIOUS_BROKEN" in a and "fastapi==99.0" in a for a in seen[1])
    evidence._replay_one(new, 2, "image-1", None, None, "x")
    assert "--previous" not in seen[2]
