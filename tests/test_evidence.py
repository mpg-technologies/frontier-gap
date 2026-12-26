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
    assert result["total"] == 0 and "incomplete" in result["startup_error"]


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
