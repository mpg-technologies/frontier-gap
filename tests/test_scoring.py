import json

import pytest

from fg.cli import main
from fg.compare import comparison
from fg.scoring import CRS, score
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
    assert main(["score", str(run)]) == 1  # The default score needs test evidence.
    assert json.loads(capsys.readouterr().out)["profile"] == "measured"
    assert main(["score", str(run), "--version", "v1"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert original["total"] == 100
    assert score(run)["status"] == "incomplete"
    assert score(run, historical=True)["total"] == 98
    (run / "test-evidence.json").write_text(json.dumps({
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
        (run / "test-evidence.json").write_text(json.dumps({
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
    (run / "test-evidence.json").write_text(json.dumps({
        "maintenance_tests": dict.fromkeys(CRS, 100), "common_faults": 101, "regression_tests": 50}))
    assert score(run)["status"] == "incomplete"


def _evidence(run):
    (run / "test-evidence.json").write_text(json.dumps({
        "maintenance_tests": dict.fromkeys(CRS, 100), "common_faults": 100, "regression_tests": 100}))


def _meta(run, **fields):
    import yaml
    path = run / "meta.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), **fields}))


def test_crashed_run_is_invalid_until_reviewed(run):
    _evidence(run)
    _meta(run, design={"outcome": "crashed", "crash_reason": "upstream timeout"})
    card = score(run)
    assert (card["status"], card["total"]) == ("invalid", None) and "design crashed: upstream timeout" in card["reason"]
    md = comparison([card])
    assert "0/1 | 0 | 1 |" in md and "upstream timeout" in md
    (run / "review.yaml").write_text("accept_crash: {design: }\n")
    assert score(run)["status"] == "incomplete"  # a decision needs a reason
    (run / "review.yaml").write_text("accept_crash: {design: the design was already complete}\n")
    assert score(run)["status"] == "scored"
    (run / "review.yaml").write_text("invalid: wrong prompt\n")
    assert score(run)["reason"] == "wrong prompt"


def test_wrong_provider_is_invalid(run):
    _evidence(run)
    _meta(run, served_mismatch=["build"])
    assert score(run)["status"] == "invalid"


def test_failing_own_tests_are_unmeasured_not_zero(run):
    _evidence(run)
    path = run / "mutation.json"
    path.write_text(json.dumps({"score": None, "reason": "the workspace's own tests fail before mutation",
                                "failed_tests": ["FAILED tests/test_zone.py"]}))
    card = score(run)
    assert card["status"] == "incomplete" and "test_zone.py" in card["reason"]
    (run / "review.yaml").write_text("own_tests_fail: the test asserts the wrong date\n")
    assert score(run)["test_strength"]["mutation"] == 0
    path.write_text(json.dumps({"score": None, "reason": "no tests found"}))
    assert score(run)["test_strength"]["mutation"] == 0


def test_comparison_names_no_winner_within_noise(run):
    _evidence(run)
    card = score(run)
    cards = [dict(card, combo=c, run=i, total=t) for c, ts in
             {"a": [88, 89, 90], "b": [87.5, 88.5, 89.5], "c": [80, 81, 82], "d": [70]}.items()
             for i, t in enumerate(ts)]
    md = comparison(cards)
    assert "| a vs b | +0.5 | 2.0 | tie |" in md and "| a vs c | +8.0 | 2.0 | different |" in md
    assert "| a vs d | +19.0 | — | not enough runs |" in md


def test_task_versions_are_never_compared(run, tmp_path, capsys):
    import shutil
    from fg.score import score as original
    root = run.parent
    for n, version in (("1", None), ("2", 2)):
        d = root / "runs/x" / n
        shutil.copytree(run, d)
        if version:
            _meta(d, task_version=version)
        (d / "card.json").write_text(json.dumps(original(d)))
    args = ["compare", str(root / "runs"), "--historical"]
    assert main(args) == 2 and "--task" in capsys.readouterr().err
    assert main([*args, "--task", "2"]) == 0 and "| 1/1 |" in capsys.readouterr().out
    with pytest.raises(ValueError, match="task versions"):
        comparison([score(root / "runs/x" / n, historical=True) for n in "12"])


def test_batches_are_compared_or_combined(run, tmp_path, capsys):
    import shutil
    from fg.score import score as original
    root = run.parent / "runs"
    for n, batch in enumerate(("a", "a", "b", "b", None), 1):
        d = root / "x" / str(n)
        shutil.copytree(run, d)
        (d / "card.json").write_text(json.dumps(original(d)))
        (d / "state.json").write_text(json.dumps({"batch": batch} if batch else {}))
    base = ["compare", str(root), "--historical"]

    def out(*args):
        assert main([*base, *args]) == 0
        return capsys.readouterr().out
    assert "| frontier | 5/5 |" in out()
    assert "| frontier | 2/2 |" in out("--batch", "a")
    both = out("--batch", "a", "--batch", "b")
    assert "| frontier [a] | 2/2 |" in both and "| frontier [a] vs frontier [b] | +0.0 | 0.0 | tie |" in both
    assert "frontier [earlier]" in out("--by-batch")
    assert main([*base, "--batch", "c"]) == 2 and "no scored runs" in capsys.readouterr().err
