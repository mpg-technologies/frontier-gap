import json

import pytest
import yaml

from fg.cli import main
from fg.compare import comparison, verdict
from fg.scoring import CONFIG, CRS, score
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
    for cr, n in yaml.safe_load(CONFIG.read_text())["changes"].items():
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
    import shutil
    saved = run.parent / "runs/x/1"  # a folder of its own: compare reads every finished run below it
    shutil.copytree(run, saved)
    (saved / "card.json").write_text(json.dumps(original))
    assert main(["compare", str(run.parent / "runs"), "--historical"]) == 0
    assert "100.00 | 98.00" in capsys.readouterr().out
    assert json.loads((saved / "card.json").read_text()) == original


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
    assert "| 1 | 0/1 | 1 | 0 | 0 | 0.0 |" in comparison([c])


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


def test_sessions_whose_provider_is_unconfirmed_are_named_not_rejected(run):
    _evidence(run)
    _meta(run, served_mismatch=[], served_by={"build": ["DeepInfra"], "CR2": "unconfirmed", "CR1": "unconfirmed",
                                              "design": "configured:ollama"})
    card = score(run)
    assert card["status"] == "scored" and card["unconfirmed"] == ["CR1", "CR2"]
    assert f"{card['combo']} run {card['run']}: provider unconfirmed for CR1, CR2" in comparison([card])


def test_an_excluded_run_with_an_unconfirmed_session_is_not_said_to_count(run):
    _evidence(run)
    _meta(run, served_mismatch=["build"], served_by={"build": ["Other"], "CR2": "unconfirmed"})
    md = comparison([score(run)])
    assert "(invalid): served by the wrong provider" in md and "provider unconfirmed for CR2" in md
    assert "These runs count" not in md and "That alone does not exclude a run" in md


def test_a_run_that_recorded_no_providers_says_so(run):
    _evidence(run)
    card = score(run)
    assert card["unconfirmed"] is None and "provider not recorded" in comparison([card])
    _meta(run, served_by={"build": ["DeepInfra"]})
    card = score(run)
    assert card["unconfirmed"] == [] and "provider" not in comparison([card]).split("## Not verified")[1].split("- ", 1)[1]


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


def _cards(card, **totals):
    """One card per total and combination; a total of None is a build below the gate."""
    return [dict(card, combo=combo, run=i, total=t, v1=t, status="below gate" if t is None else "scored")
            for combo, ts in totals.items() for i, t in enumerate(ts, 1)]


def _row(md, start):
    return next(line for line in md.splitlines() if line.startswith(start))


def test_comparison_names_no_winner_within_noise(run):
    _evidence(run)
    md = comparison(_cards(score(run), a=[88, 89, 90], b=[87.5, 88.5, 89.5], c=[80, 81, 82], d=[70]))
    assert "| a vs b | +0.5 | 2.3 | inconclusive |" in md and "| a vs c | +8.0 | 2.3 | different |" in md
    assert "| a vs d | +19.0 | — | inconclusive |" in md


def test_margins_come_from_the_two_combinations_compared():
    medium, high = [89.0, 87.7, 84.2, 84.4, 86.6], [88.3, 89.2, 87.3, 88.1, 87.3]
    gap, margin, word = verdict(high, medium)
    assert (round(gap, 2), round(margin, 2), word) == (1.66, 2.56, "inconclusive")


def test_a_clear_gap_is_different():
    assert verdict([90, 91, 90, 91, 90], [80, 81, 80, 81, 80])[2] == "different"


@pytest.mark.parametrize("a,b", [([0, 0, 0], [0, 0, 0]), ([90, 90], [80, 80]), ([90], [80, 81])])
def test_no_certainty_without_spread_or_repeats(a, b):
    assert verdict(a, b)[1:] == (None, "inconclusive")


def test_one_side_without_spread_still_has_a_margin():
    _, margin, word = verdict([90, 90], [80, 81])  # rounding can put the degrees of freedom just below 1
    assert margin == pytest.approx(6.355) and word == "different"


def test_other_combinations_do_not_change_a_verdict(run):
    _evidence(run)
    card, pair = score(run), {"a": [88, 89, 90], "b": [87.5, 88.5, 89.5]}
    alone, beside = (comparison(_cards(card, **pair, **more)) for more in ({}, {"c": [95, None, None, 60]}))
    assert _row(alone, "| a vs b |") == _row(beside, "| a vs b |")


def test_a_combination_whose_builds_all_fail_is_still_compared(run):
    _evidence(run)
    md = comparison(_cards(score(run), a=[None, None, None], b=[89, 90, 91]))
    assert "| a vs b | -90.0 | 2.5 | different |" in md
    assert _row(md, "| a |").endswith("| 0.0 | — | 0.0 | 0.0 | — |")


def test_delivery_counts_failed_builds_beside_the_score_of_successful_ones(run):
    _evidence(run)
    md = comparison(_cards(score(run), a=[94, 96, None, None, None]))
    assert "| a | 5 | 2/5 | 3 | 0 | 0 | 38.0 | 64.7 | 0.0 | 96.0 | 95.0 |" in md


def test_invalid_and_incomplete_runs_have_their_own_columns(run):
    _evidence(run)
    cards = _cards(score(run), a=[90, 91, 92, 93])
    cards[1].update(status="invalid", total=None, reason="wrong provider")
    cards[2].update(status="incomplete", total=None, reason="no evidence")
    md = comparison(cards)
    assert "| a | 4 | 2/4 | 0 | 1 | 1 | 91.5 |" in md  # neither counts as zero
    assert "a run 2 (invalid): wrong provider" in md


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
    assert "| frontier | 5 | 5/5 |" in out()
    assert "| frontier | 2 | 2/2 |" in out("--batch", "a")
    both = out("--batch", "a", "--batch", "b")
    assert "| frontier [a] | 2 | 2/2 |" in both and "| frontier [a] vs frontier [b] | +0.0 | — | inconclusive |" in both
    assert "frontier [earlier]" in out("--by-batch")
    assert main([*base, "--batch", "c"]) == 2 and "no scored runs" in capsys.readouterr().err


DEAD = {"ok": False, "app_fault": True, "infrastructure": False, "startup_error": "app did not become healthy\ntrace",
        "total": 0, "passed": 0, "by_tag": {}, "failed": [], "failed_tags": {}}


def _break(run, *crs, hidden=DEAD):
    for cr in crs:
        path = run / f"footprint-{cr}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "hidden": hidden}))


def test_a_build_that_never_starts_counts_as_zero(run):
    (run / "tests.json").write_text(json.dumps(DEAD))
    card = score(run)
    assert card["status"] == "below gate" and "did not become healthy" in card["reason"]
    assert "| 1 | 0/1 | 1 | 0 | 0 | 0.0 |" in comparison([card])


def test_an_app_broken_by_one_change_loses_that_stage(run):
    _evidence(run)
    whole = score(run)
    _break(run, "CR3")
    card = score(run)
    assert card["status"] == "scored" and card["v1"] is not None
    assert card["stages"]["CR3"]["change_correctness"] == card["stages"]["CR3"]["footprint"] == 0
    assert card["stages"]["CR3"]["regression_avoidance"] == 0
    assert card["stages"]["CR4"]["regression_avoidance"] == 100  # repaired by the next change
    assert card["maintenance"]["change_correctness"] == card["maintenance"]["regression_avoidance"] == 80
    assert card["areas"]["correctness"] == 100 and card["total"] < whole["total"]
    assert "| 1 | 1/1 | 0 | 0 | 0 |" in comparison([card])


def test_an_app_left_broken_loses_its_final_marks_too(run):
    _evidence(run)
    _break(run, "CR5")
    card = score(run)
    assert card["areas"]["correctness"] == card["acceptance"] == 50 and card["status"] == "scored"
    _break(run, *CRS)
    card = score(run)
    assert card["maintenance"]["change_correctness"] == 0 and card["status"] == "scored"
    comparison([card, {**card, "suite": "original", "run": "2"}])  # nothing says which suite it was: no conflict


def test_a_feature_first_seen_failing_after_a_breakdown_is_not_a_regression(run):
    _break(run, "CR3")
    path = run / "footprint-CR4.json"
    f = json.loads(path.read_text())
    h = f["hidden"]
    h.update(failed=["x"], failed_tags={"x": ["cr:CR3"]}, passed=h["passed"] - 1)
    h["by_tag"]["cr:CR3"]["passed"] -= 1
    path.write_text(json.dumps(f))
    assert score(run, historical=True)["stages"]["CR4"]["regression_avoidance"] == 100


def test_an_unexplained_failure_is_still_not_a_low_score(run):
    _evidence(run)
    _break(run, "CR3", hidden={**DEAD, "app_fault": False})
    assert score(run)["status"] == "incomplete"


@pytest.mark.parametrize("name", ["evidence", "acceptance", "score-build", "CR1", "review-final"])
def test_runs_scored_in_different_images_are_not_compared(run, name):
    _evidence(run)
    card = score(run)
    a, b = ({**card, "run": n, "images": {name: n}} for n in ("1", "2"))
    with pytest.raises(ValueError, match=f"different {name} images"):
        comparison([a, b])
    comparison([a, {**b, "images": {}}])  # older runs did not record it
    comparison([a, {**b, "status": "incomplete", "total": None}])
    if name == "score-build":  # a build below the gate counts as zero, so its image matters too
        with pytest.raises(ValueError, match="different score-build images"):
            comparison([a, {**b, "status": "below gate", "total": None}])


def test_swapped_images_are_different(run):
    _evidence(run)
    card = score(run)
    with pytest.raises(ValueError, match="different"):
        comparison([{**card, "run": "1", "images": {"score-build": "a", "CR1": "b"}},
                    {**card, "run": "2", "images": {"score-build": "b", "CR1": "a"}}])


def test_unrecorded_images_are_named_in_the_report(run):
    _evidence(run)
    card = score(run)
    assert "score-build" in card["unrecorded_images"] and "CR1" in card["unrecorded_images"]
    md = comparison([card]).split("## Not verified")[1]
    assert "image not recorded for score-build, CR1" in md and f"{card['combo']} run {card['run']}" in md
    images = dict.fromkeys(["score-build", *CRS, "review-final"], "s:1")
    _meta(run, scorer_images=images, served_by={"build": ["DeepInfra"]})
    card = score(run)
    assert card["images"] == images
    # this older evidence never recorded an image of its own
    assert card["unrecorded_images"] == ["evidence"]


def test_a_build_below_the_gate_names_its_image(run):
    (run / "tests.json").write_text(json.dumps(DEAD))
    _meta(run, scorer_images={"score-build": "s:1"})
    card = score(run)
    assert card["status"] == "below gate" and card["images"] == {"score-build": "s:1"} and card["unrecorded_images"] == []


def test_a_finished_run_without_a_card_is_still_compared(run, capsys):
    import shutil
    saved = run.parent / "runs/x/1"
    shutil.copytree(run, saved)
    (saved / "state.json").write_text('{"done": true}')
    assert not (saved / "card.json").exists()
    assert main(["compare", str(run.parent / "runs"), "--historical"]) == 0
    assert "| 1 | 1/1 |" in capsys.readouterr().out
    (saved / "state.json").write_text('{"done": false}')
    assert main(["compare", str(run.parent / "runs"), "--historical"]) == 2


def test_an_unfinished_replay_is_not_scored(run, monkeypatch):
    _evidence(run)
    for cr in CRS:
        f = json.loads((run / f"footprint-{cr}.json").read_text())["hidden"]
        (run / "acceptance-replay").mkdir(exist_ok=True)
        (run / f"acceptance-replay/{cr}.json").write_text(json.dumps(
            {**f, "identity": {"suite": "s", "image": "i", "commit": "c"}}))
    (run / "acceptance-replay/PENDING").touch()
    card = score(run, replay=True)
    assert card["status"] == "incomplete" and "fg evidence" in card["reason"] and "not finished" in card["reason"]
    assert score(run)["status"] == "scored"  # the other profiles do not use the replay


@pytest.mark.parametrize("meta", [None, "", "combo: null\n"])
def test_a_finished_run_without_its_records_is_named_as_incomplete(run, capsys, meta):
    import shutil
    root = run.parent / "runs"
    shutil.copytree(run, root / "x/1")
    for folder in ("other/1", "x/2"):
        (root / folder).mkdir(parents=True)
        (root / folder / "state.json").write_text('{"done": true}')
        if meta is not None:
            (root / folder / "meta.yaml").write_text(meta)
    (root / "x/1/state.json").write_text('{"done": true}')
    assert main(["compare", str(root), "--historical"]) == 1
    out = capsys.readouterr().out
    assert "- other run 1 (incomplete): missing" in out and "- x run 2 (incomplete): missing" in out


def _setup(harness="pi 1", limit=131072, most=3):
    return {"harness": harness, "model": "m", "provider": "p", "reply_limit": limit,
            "continue": {"message": "go on", "most": most}}


def _with(cards, combo, setup):
    return [dict(c, setup=setup) if c["combo"] == combo else c for c in cards]


@pytest.mark.parametrize("x,y,refused", [
    (_setup(), _setup(limit=393216), None),  # each model has its own limit
    (_setup(), _setup("claude-code 2"), None),
    (_setup(), _setup("pi 2"), "harness"),
    (_setup(), _setup(most=4), "continue"), (_setup(), None, "setup")])
def test_comparison_refuses_combinations_run_under_other_rules(run, x, y, refused):
    _evidence(run)
    cards = _with(_with(_cards(score(run), x=[88, 89], y=[80, 81]), "x", x), "y", y)
    if refused is None:
        assert "| x vs y |" in comparison(cards)
        return
    with pytest.raises(ValueError, match=refused):
        comparison(cards)


def test_comparison_refuses_one_combination_with_two_limits(run):
    _evidence(run)
    a, b = _cards(score(run), x=[88, 89])
    with pytest.raises(ValueError, match="reply_limit"):
        comparison([dict(a, setup=_setup()), dict(b, setup=_setup(limit=32000))])


def _reply(**kw):
    return {"limit": 131072, "cut": 0, "continued": 0, "ended": "end", "minutes": 5.0, "over_minutes": 0,
            "over_usd": 0, **kw}


def test_comparison_reports_reply_limits_and_cut_offs(run):
    _evidence(run)
    a, b = (dict(c, setup=_setup()) for c in _cards(score(run), x=[88, 89]))
    a["replies"] = {"CR5": _reply(cut=2, continued=1, ended="length", over_minutes=1.5), "CR2": _reply()}
    b["replies"] = {"CR5": _reply(cut=1), "CR2": _reply()}
    md = comparison([a, b])
    assert "## Reply limits" in md and "neither harness logs" in md.lower()
    assert _row(md, "| x | 131,072") == "| x | 131,072 | 3 | 1 | 1 | 10.0 |"
    assert "x run 1 CR5: last reply cut off" in md and "x run 1 CR5: 1.5 minutes over" in md
    assert "can include some that a full context caused" in md
    assert "GPT" in md  # the fixed roles cannot show a cut-off


def test_comparison_names_cut_offs_of_unclear_cause(run):
    _evidence(run)
    a = dict(_cards(score(run), x=[88])[0], setup=_setup(), replies={"CR5": _reply(cut=1, ended="unclear"), "CR2": _reply(ended="context")})
    md = comparison([a])
    assert "x run 1 CR5: last reply cut off, by its limit or a full context" in md and "x run 1 CR2: the context was full" in md
    assert _row(md, "| x | 131,072") == "| x | 131,072 | 1 | 0 | 1 | 10.0 |"
