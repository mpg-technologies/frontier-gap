import json
from pathlib import Path

import yaml

from fg.report import report
from fg.score import WEIGHTS, points, score, static_quality

CRS = ["CR1", "CR2", "CR3", "CR4", "CR5"]
REF_QUALITY = json.loads((Path(__file__).parent / "fixtures" / "ref_quality.json").read_text())


def _tests_json(base_passed=72, base_total=72):
    return {"ok": True, "total": base_total + 10, "passed": base_passed + 7,
            "by_tag": {"base": {"passed": base_passed, "total": base_total},
                       "ambiguity:A1": {"passed": 2, "total": 2}, "ambiguity:A2": {"passed": 1, "total": 2}}}


def footprint_json(cr, src_lines=10, base_failed=(), startup_error=None):
    return {"files": 2, "lines_added": src_lines, "lines_removed": 0, "src_files": 1, "src_lines": src_lines,
            "hidden": {"ok": startup_error is None, "startup_error": startup_error,
                       "by_tag": {f"cr:{cr}": {"passed": 4, "total": 4}}},
            "base_failed": list(base_failed)}


def make_run(tmp_path, name="run1", combo="frontier", base_passed=72, rubric=True, crs=CRS, quality=None, extra_meta=None,
             final=False, final_quality=None, final_code=5):
    d = tmp_path / name
    d.mkdir()
    (d / "tests.json").write_text(json.dumps(_tests_json(base_passed)))
    (d / "quality.json").write_text(json.dumps(quality or REF_QUALITY))
    (d / "mutation.json").write_text(json.dumps({"killed": 40, "survived": 10, "total": 50, "score": 80.0, "reason": None}))
    for cr in crs:
        (d / f"footprint-{cr}.json").write_text(json.dumps(footprint_json(cr)))
    if rubric:
        (d / "rubric.yaml").write_text(yaml.safe_dump({
            "design": {k: 5 for k in ("decisions", "boundaries", "time_model", "consistency", "change_points", "testing")},
            "code": {k: 5 for k in ("dry", "srp", "kiss", "yagni", "extensibility", "errors", "naming", "testability")}}))
    if final:
        (d / "quality-final.json").write_text(json.dumps(final_quality or REF_QUALITY))
        (d / "rubric-final.yaml").write_text(yaml.safe_dump({
            "design": {k: 5 for k in ("decisions", "boundaries", "time_model", "consistency", "change_points", "testing")},
            "code": {k: final_code for k in ("dry", "srp", "kiss", "yagni", "extensibility", "errors", "naming",
                                             "testability")}}))
    (d / "meta.yaml").write_text(yaml.safe_dump({"combo": combo, "run": name, "cost_usd": 1.5, "minutes": 40,
                                                **(extra_meta or {})}))
    return d


def test_piecewise_linear():
    assert points(0, good=0, bad=10) == 100
    assert points(5, good=0, bad=10) == 50
    assert points(20, good=0, bad=10) == 0
    assert points(-3, good=0, bad=10) == 100
    assert points(80, good=80, bad=20) == 100 and points(50, good=80, bad=20) == 50


def test_reference_like_run_scores_full_marks(tmp_path):
    card = score(make_run(tmp_path))
    assert card["entry_bar"] is True
    assert all(a["complete"] for a in card["areas"].values())
    assert card["areas"]["static_quality"]["score"] == 100
    assert card["total"] == 100
    assert card["recorded"]["ambiguity"] == {"passed": 3, "total": 4}
    assert card["recorded"]["cost_usd"] == 1.5


def test_entry_bar_gate(tmp_path):
    card = score(make_run(tmp_path, base_passed=64))  # 64/72 = 88.9%
    assert card["entry_bar"] is False and card["total"] is None
    assert card["areas"]["static_quality"]["score"] is not None  # still recorded


def test_missing_inputs(tmp_path):
    card = score(make_run(tmp_path, rubric=False, crs=CRS[:3]))
    assert card["areas"]["design_rubric"] == {"score": None, "complete": False, "reason": "rubric.yaml missing"}
    assert card["areas"]["maintainer"]["complete"] is False
    assert "CR4" in card["areas"]["maintainer"]["reason"]
    assert card["total"] is None


def test_regressions_cost_maintainer_points(tmp_path):
    clean = score(make_run(tmp_path, "a"))["areas"]["maintainer"]["score"]
    d = make_run(tmp_path, "b")
    (d / "footprint-CR2.json").write_text(json.dumps(footprint_json("CR2", base_failed=["t1", "t2"])))
    card = score(d)
    assert card["areas"]["maintainer"]["score"] < clean
    assert card["areas"]["maintainer"]["regressions"] == {"CR1": [], "CR2": ["t1", "t2"], "CR3": [], "CR4": [], "CR5": []}


def test_failures_already_there_are_not_regressions(tmp_path):
    d = make_run(tmp_path, base_passed=70)  # two base tests failed in the agent's own build
    tests = json.loads((d / "tests.json").read_text())
    tests["failed"] = ["t1", "t2", "amb"]
    tests["failed_tags"] = {"t1": ["base"], "t2": ["base"], "amb": ["ambiguity:A1"]}
    (d / "tests.json").write_text(json.dumps(tests))
    for cr in CRS:
        (d / f"footprint-{cr}.json").write_text(json.dumps(footprint_json(cr, base_failed=["t1", "t2"])))
    m = score(d)["areas"]["maintainer"]
    assert all(v == [] for v in m["regressions"].values()), m
    assert m["score"] == 100, m


def test_missing_tests_json_says_why(tmp_path):
    d = make_run(tmp_path)
    (d / "tests.json").unlink()
    card = score(d)
    assert card["entry_bar"] is False and card["total"] is None
    assert card["recorded"]["entry_reason"] == "tests.json missing"


def test_infrastructure_failure_in_footprint_is_incomplete(tmp_path):
    d = make_run(tmp_path)
    (d / "footprint-CR3.json").write_text(json.dumps(footprint_json("CR3", startup_error="dependency install failed")))
    m = score(d)["areas"]["maintainer"]
    assert m["complete"] is False and "CR3" in m["reason"]


def test_report_skips_incomplete_areas(tmp_path):
    full = score(make_run(tmp_path, "f1", "frontier"))
    partial = score(make_run(tmp_path, "o1", "open", crs=CRS[:2]))
    md = report([full, partial], baseline="frontier")
    open_row = next(line for line in md.splitlines() if line.startswith("| open |"))
    assert open_row.split("|")[3].strip() == "n/a (1 incomplete)"
    nameless = {**full, "recorded": {**full["recorded"], "combo": None}}
    assert "| unknown |" in report([full, nameless], baseline="frontier")


def test_worse_quality_scores_lower(tmp_path):
    messy = {**REF_QUALITY, "dup_pct": 8.0, "cc_max": 22, "funcs_over_10": 6}
    assert score(make_run(tmp_path, quality=messy))["areas"]["static_quality"]["score"] < 100


def test_report_percent_of_baseline(tmp_path):
    cards = [score(make_run(tmp_path, f"f{i}", "frontier")) for i in range(3)]
    worse = {**REF_QUALITY, "dup_pct": 5.0}
    cards += [score(make_run(tmp_path, f"o{i}", "open", quality=worse)) for i in range(3)]
    md = report(cards, baseline="frontier")
    assert "| frontier |" in md and "| open |" in md
    assert "100%" in md
    open_row = next(line for line in md.splitlines() if line.startswith("| open |"))
    static = open_row.split("|")[4]  # ["", combo, runs, maintainer, static_quality, ...]
    assert static.strip().endswith("(96%)")                       # 5% duplication costs static quality
    frontier_row = next(line for line in md.splitlines() if line.startswith("| frontier |"))
    assert frontier_row.count("(100%)") == 6


def test_recorded_includes_outcome_fields(tmp_path):
    meta = {"outcome": "budget", "asked": ["A2"], "late_questions": 1, "tool_calls": 12, "no_tools": False}
    rec = score(make_run(tmp_path, extra_meta=meta))["recorded"]
    assert {k: rec[k] for k in meta} == meta
    bare = score(make_run(tmp_path, "bare"))["recorded"]
    assert all(bare[k] is None for k in meta)


def test_report_lists_outcomes(tmp_path):
    cards = [score(make_run(tmp_path, f"f{i}", extra_meta={"outcome": o, "no_tools": o == "budget"}))
             for i, o in enumerate(["done", "done", "budget"])]
    md = report(cards, baseline="frontier")
    assert "Outcomes: 3 runs: 2 done, 1 budget" in md
    assert "no tools: f2" in md


def test_stage1_cards_without_outcome_still_report(tmp_path):
    card = score(make_run(tmp_path))
    assert "outcome" not in card["recorded"] or card["recorded"]["outcome"] is None
    md = report([card], baseline="frontier")
    assert "Outcomes: 1 runs: 1 unknown" in md
    old = {**card, "recorded": {k: v for k, v in card["recorded"].items() if k != "outcome"}}
    assert "1 unknown" in report([old], baseline="frontier")


def test_final_code_is_scored_apart_from_the_total(tmp_path):
    card = score(make_run(tmp_path, final=True, final_code=3, final_quality={**REF_QUALITY, "dup_pct": 5.0}))
    assert card["total"] == 100  # the build's scores only
    assert card["final"]["code_rubric"] == {"score": 50.0, "complete": True}
    assert card["final"]["design_rubric"]["score"] == 100
    assert card["final"]["static_quality"]["score"] < 100


def test_final_code_missing_is_incomplete_not_an_error(tmp_path):
    card = score(make_run(tmp_path))
    assert card["total"] == 100
    assert card["final"]["code_rubric"] == {"score": None, "complete": False, "reason": "rubric-final.yaml missing"}
    assert card["final"]["static_quality"]["reason"] == "quality-final.json missing"


def test_report_shows_code_before_and_after_the_change_requests(tmp_path):
    cards = [score(make_run(tmp_path, f"f{i}", "frontier", final=True, final_code=3)) for i in range(2)]
    cards.append(score(make_run(tmp_path, "o1", "open")))  # an older run with no final review
    after = report(cards, baseline="frontier").split("## After the change requests")[1]
    assert "| frontier | 2 | 100.0 → 100.0 (+0.0) | 100.0 → 100.0 (+0.0) | 100.0 → 50.0 (−50.0) |" in after
    assert "| open | 0 | n/a | n/a | n/a |" in after


def test_an_app_that_does_not_start_after_a_change_scores_zero_for_it(tmp_path):
    d = make_run(tmp_path)
    whole = score(d)["areas"]["maintainer"]["score"]
    f = footprint_json("CR3", startup_error="app did not become healthy")
    f["hidden"]["app_fault"] = True
    (d / "footprint-CR3.json").write_text(json.dumps(f))
    area = score(d)["areas"]["maintainer"]
    assert area["complete"] and area["per_cr"]["CR3"] == 0 and area["score"] == whole * 4 / 5


def test_unusable_code_scores_zero_and_is_complete():
    w = yaml.safe_load(WEIGHTS.read_text())
    broken = {**REF_QUALITY, "unusable": "does not parse: b.py", "ruff_issues": None}
    assert static_quality(broken, w["static_quality"], w["reference_loc"]) == {
        "score": 0.0, "complete": True, "reason": "does not parse: b.py"}
    usable = static_quality({**REF_QUALITY, "unusable": None}, w["static_quality"], w["reference_loc"])
    assert usable == static_quality(REF_QUALITY, w["static_quality"], w["reference_loc"])  # as in older files
