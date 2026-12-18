import json

import pytest

from fg.cli import main
from fg.compare import comparison
from fg.score_v2 import CRS, score
from test_score import make_run


@pytest.fixture
def run(tmp_path):
    topics = [f"A{i}" for i in range(1, 6)]
    d = make_run(tmp_path, final=True, extra_meta={"asked": topics})
    counts = {"base": 72, **{f"ambiguity:{k}": 2 for k in topics}}

    def snapshot():
        return {"ok": True, "failed": [], "failed_tags": {}, "total": sum(counts.values()),
                "passed": sum(counts.values()), "by_tag": {k: {"passed": n, "total": n} for k, n in counts.items()}}

    (d / "tests.json").write_text(json.dumps(snapshot()))
    for cr, n in zip(CRS, [6, 4, 6, 4, 6]):
        counts[f"cr:{cr}"] = n
        (d / f"footprint-{cr}.json").write_text(json.dumps({
            "hidden": snapshot(), "src_lines": 5, "src_files": 1, "changed": ["tests/test_new.py"]}))
    return d


def test_profiles_and_defaults(run, capsys):
    assert main(["score", str(run)]) == 1  # v2 is the default, and this run has no test evidence yet
    assert json.loads(capsys.readouterr().out)["version"] == "v2"
    assert main(["score", str(run), "--version", "v1"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert original["total"] == 100
    assert score(run)["status"] == "incomplete"
    assert score(run, historical=True)["total"] == 98
    (run / "test-evidence-v2.json").write_text(json.dumps({
        "maintenance_tests": dict.fromkeys(CRS, 60), "common_faults": 50, "regression_tests": 0}))
    assert score(run)["total"] == 93.2
    assert score(run, historical=True)["total"] == 98
    (run / "card.json").write_text(json.dumps(original))
    assert main(["compare", str(run.parent.parent), "--historical"]) == 0
    assert "100.00 | 98.00" in capsys.readouterr().out
    assert json.loads((run / "card.json").read_text()) == original


@pytest.mark.parametrize("tag", ["base", "cr:CR1", "ambiguity:A2"])
def test_regression_persists_until_repaired(run, tag):
    for cr in ["CR2", "CR3"]:
        path = run / f"footprint-{cr}.json"
        f = json.loads(path.read_text())
        h = f["hidden"]
        h.update(failed=["x"], failed_tags={"x": [tag]}, passed=h["passed"] - 1)
        h["by_tag"][tag]["passed"] -= 1
        path.write_text(json.dumps(f))
    card = score(run, historical=True)
    assert card["maintenance"]["regression_avoidance"] == 60
    assert card["total"] == 95.2


def test_gate_and_missing_measurements(run):
    path = run / "tests.json"
    h = json.loads(path.read_text())
    h["by_tag"]["base"]["total"] = 71
    path.write_text(json.dumps(h))
    assert score(run, historical=True)["status"] == "incomplete"
    h["by_tag"]["base"] = {"passed": 64, "total": 72}
    h.update(passed=74, failed=list("abcdefgh"), failed_tags=dict.fromkeys("abcdefgh", ["base"]))
    path.write_text(json.dumps(h))
    c = score(run, historical=True)
    assert c["status"] == "below gate" and c["total"] is None
    assert "0/1 | 1 | 0" in comparison([c])


def test_final_quality_and_test_proxy(run):
    path = run / "footprint-CR5.json"
    f = json.loads(path.read_text())
    f["changed"] = ["docs/testing.md"]
    path.write_text(json.dumps(f))
    assert score(run, historical=True)["total"] == 97
    (run / "quality-final.json").unlink()
    assert score(run, historical=True)["total"] is None


def test_historical_range_brackets_full_scores(run):
    estimate = score(run, historical=True)
    for index, value in enumerate((0, 100)):
        (run / "test-evidence-v2.json").write_text(json.dumps({
            "maintenance_tests": dict.fromkeys(CRS, value), "common_faults": value, "regression_tests": value}))
        assert score(run)["total"] == estimate["full_range"][index]
    with pytest.raises(ValueError):
        comparison([score(run), estimate])


def test_declining_code_review_and_incomplete_evidence(run):
    import yaml
    path = run / "rubric-final.yaml"
    rubric = yaml.safe_load(path.read_text())
    rubric["code"] = dict.fromkeys(rubric["code"], 1)
    path.write_text(yaml.safe_dump(rubric))
    c = score(run, historical=True)
    assert c["areas"]["code_rubric"] == 50
    assert c["total"] == 91  # 5 points from endpoint mean, 2 from quality loss
    (run / "test-evidence-v2.json").write_text(json.dumps({
        "maintenance_tests": dict.fromkeys(CRS, 100), "common_faults": 101, "regression_tests": 50}))
    assert score(run)["status"] == "incomplete"
