"""Scoring and reporting with hard changes, on the made-up set."""
import json

import pytest
import yaml

from fg.changes import HARD
from fg.compare import comparison
from fg.run_artifacts import TASK_VERSION
from fg.scoring import CONFIG, CRS, change_correctness, score
from test_scoring import _break, _evidence, _meta
from test_scoring import _cards as plain_cards
from test_scoring import run as plain_run  # noqa: F401


@pytest.fixture
def run(plain_run):  # noqa: F811
    _meta(plain_run, task_version=TASK_VERSION)
    return plain_run


def _cards(card, **totals):
    return [dict(c, alternatives={"new_equal": c["total"], "old_equal": c["total"]}) for c in plain_cards(card, **totals)]


POINTS = yaml.safe_load(CONFIG.read_text())
DOUBLE, EQUAL = POINTS["change_weights"], dict.fromkeys(CRS, 1)


def test_points_add_up_to_100():
    areas, maintenance, old = POINTS["areas"], POINTS["maintenance"], POINTS["old_points"]
    assert sum(areas.values()) == 100 and sum(maintenance.values()) == areas["maintainer"]
    moved = areas["correctness"] - old["correctness"] + maintenance["change_correctness"] - old["change_correctness"]
    assert moved == 0
    assert sum(POINTS["test_strength"].values()) == areas["test_strength"]
    assert DOUBLE == {cr: 2 if cr in HARD else 1 for cr in CRS}


@pytest.mark.parametrize("passed,double,equal", [
    ({"CR4": 0}, 77.8, 83.3),                         # one hard change fails completely
    ({"CR4": .5, "CR5": .5, "CR6": .5}, 66.7, 75.0),  # half of every hard change
    ({"CR1": 0}, 88.9, 83.3)])                        # one of the other changes
def test_hard_changes_count_double(passed, double, equal):
    shares = {cr: passed.get(cr, 1) for cr in CRS}
    assert round(change_correctness(shares, DOUBLE), 1) == double
    assert round(change_correctness(shares, EQUAL), 1) == equal


def _fail(run, cr, *, blocked=False):
    """Every check of a change fails in its own stage, and nothing else does."""
    path = run / f"footprint-{cr}.json"
    f = json.loads(path.read_text())
    h, tag = f["hidden"], f"cr:{cr}"
    names = [f"{cr}-{i}" for i in range(h["by_tag"][tag]["total"])]
    h.update(failed=names, failed_tags=dict.fromkeys(names, [tag]), passed=h["passed"] - len(names),
             blocked=names[:1] if blocked else [])
    h["by_tag"][tag]["passed"] = 0
    path.write_text(json.dumps(f))


def _perfect(run):
    _evidence(run)
    (run / "mutation.json").write_text(json.dumps({**json.loads((run / "mutation.json").read_text()), "score": 100}))


def test_the_total_and_both_alternatives(run):
    _perfect(run)
    whole = score(run)
    assert whole["total"] == 100 and whole["alternatives"] == {"new_equal": 100, "old_equal": 100}
    _fail(run, "CR4")  # change correctness, plus 0.5 for change size, which is multiplied by the share of checks passed
    card = score(run)
    assert card["total"] == 95.7 and card["alternatives"] == {"new_equal": 96.7, "old_equal": 98.0}


def test_old_points_also_restore_base_correctness(run):
    _perfect(run)
    path = run / "tests.json"
    h = json.loads(path.read_text())
    h["by_tag"]["base"]["passed"] = 68
    h.update(passed=h["passed"] - 4, failed=list("abcd"), failed_tags=dict.fromkeys("abcd", ["base"]))
    path.write_text(json.dumps(h))
    lost = 100 - 100 * (1 + 68 / 72) / 2  # of base correctness, in percent
    card = score(run)
    assert card["total"] == card["alternatives"]["new_equal"] == round(100 - .12 * lost, 1)
    assert card["alternatives"]["old_equal"] == round(100 - .20 * lost, 1)


def test_a_blocked_check_counts_as_failed_and_is_reported(run):
    _evidence(run)
    assert score(run)["blocked"] == {} and "Blocked checks" not in comparison([score(run)])
    _fail(run, "CR4", blocked=True)
    card = score(run)
    assert card["blocked"] == {"CR4": ["CR4-0"]} and card["stages"]["CR4"]["passed"] == 0
    line = next(row for row in comparison([card]).split("## Not verified")[1].splitlines() if row.startswith("- Blocked checks:"))
    assert "(CR4: 1)" in line and "CR4-0" not in line and card["combo"] in line


def test_the_report_says_when_a_verdict_depends_on_the_weights(run):
    _evidence(run)
    cards = _cards(score(run), a=[88, 89, 90], b=[80, 81, 82])
    steady = comparison(cards).split("## Verdicts under other weights")[1]
    assert "| a vs b | a ahead | a ahead | a ahead | same |" in steady and "holds only with" not in steady
    for c in cards:
        c["alternatives"] = {"new_equal": c["total"], "old_equal": 85 + c["run"]}
    assert "| a vs b | a ahead | a ahead | inconclusive | holds only with the score and new points |" in comparison(cards)
    for c in cards:
        c["alternatives"] = {"new_equal": 170 - c["total"], "old_equal": 170 - c["total"]}
    assert "| a vs b | a ahead | b ahead | b ahead | reversed |" in comparison(cards)


def test_a_build_below_the_gate_is_zero_under_every_weighting(run):
    _evidence(run)
    cards = _cards(score(run), a=[89, 90, 91], b=[None, None, None])
    for c in cards:
        if c["total"] is None:
            del c["alternatives"]  # nothing was measured
    assert "| a vs b | a ahead | a ahead | a ahead | same |" in comparison(cards)


def test_a_check_blocked_by_an_earlier_fault_is_not_a_regression(run):
    """CR5 leaves the app dead and pays for it. CR6 repairs it, but CR5's version cannot create the older data."""
    _evidence(run)
    _break(run, "CR5")
    path = run / "footprint-CR6.json"
    f = json.loads(path.read_text())
    h = f["hidden"]
    tags = {"up4": ["cr:CR4"], "up6": ["cr:CR6"]}
    h.update(failed=list(tags), failed_tags=tags, blocked=list(tags), passed=h["passed"] - 2)
    for tag, in tags.values():
        h["by_tag"][tag]["passed"] -= 1
    path.write_text(json.dumps(f))
    stage = score(run)["stages"]["CR6"]
    assert stage["regression_avoidance"] == 100 and stage["passed"] == stage["total"] - 1
    h["blocked"] = ["up6"]  # the CR4 check failed on its own: that is one
    path.write_text(json.dumps(f))
    assert score(run)["stages"]["CR6"]["regression_avoidance"] == 0


def _qa(run, *rounds):
    """The question log: per design round, the topics asked about (None: a message without questions)."""
    from fg.eval.simuser import NO_QUESTIONS
    (run / "qa.jsonl").write_text("".join(json.dumps({
        "phase": "design", "reply": None if topics is None else NO_QUESTIONS if topics == "late" else "the answers",
        "classification": {"questions": [{"text": "?", "match": t} for t in (["A3"] if topics == "late" else topics or [])]},
    }) + "\n" for topics in rounds))


def _fail_topic(run, topic, *files):
    for name in files:
        path = run / name
        data = json.loads(path.read_text())
        h = data.get("hidden", data)
        tag = f"ambiguity:{topic}"
        h["failed"].append(f"{topic}-0")
        h["failed_tags"][f"{topic}-0"] = [tag]
        h["passed"] -= 1
        h["by_tag"][tag]["passed"] -= 1
        path.write_text(json.dumps(data))


def _rules(md):
    return md.split("## Rules the brief leaves open")[1].split("\n## ")[0]


def test_the_report_names_an_answer_the_final_code_does_not_follow(run):
    _evidence(run)
    _qa(run, ["A3", "A5"], None)
    _fail_topic(run, "A3", "tests.json", *(f"footprint-{cr}.json" for cr in CRS))
    card = score(run)
    assert card["topics"]["A3"] == {"asked": True, "answered": True, "build": [1, 2], "final": [1, 2]}
    text = _rules(comparison([card]))
    assert f"| {card['combo']} | 0/1 | 1/1 | 1/1 | 1/1 | 1/1 |" in text  # who may cancel comes first
    assert f"- {card['combo']} run {card['run']}: A3 (failed at build and in the final code)" in text


@pytest.mark.parametrize("files, named", [
    (["tests.json"], None),  # repaired later: the final code follows the answer
    (["footprint-CR6.json"], "A3 (held at build, failed in the final code)")])
def test_only_the_final_code_decides_whether_an_answer_was_followed(run, files, named):
    _evidence(run)
    _qa(run, ["A3"], None)
    _fail_topic(run, "A3", *files)
    text = _rules(comparison([score(run)]))
    assert (named in text) if named else "Answer supplied" not in text


@pytest.mark.parametrize("rounds", [
    [["A1"], None],  # never asked
    [["A1"], "late", None],  # asked after the last round of questions: told to decide
    [["A3"]]])  # the session ended before the answer was sent
def test_a_failure_without_a_delivered_answer_is_not_called_ignored(run, rounds):
    _evidence(run)
    _qa(run, *rounds)
    _fail_topic(run, "A3", "footprint-CR6.json")
    card = score(run)
    assert card["topics"]["A3"]["answered"] is False and "Answer supplied" not in comparison([card])


ROUND = {"phase": "design", "reply": "the answers", "classification": {"questions": [{"text": "?", "match": "A3"}]}}


@pytest.mark.parametrize("log", [
    None, json.dumps(ROUND)[:-9], '"text"\n', json.dumps({"phase": "design"}) + "\n" + json.dumps(ROUND),
    *("\n".join(map(json.dumps, [{**ROUND, "classification": c}, ROUND])) for c in ("text", {"questions": ["?"]}, {"questions": 5},
                                                                                  {"questions": [{"match": ["A3"]}]}))])
def test_an_unusable_question_log_costs_no_score_and_claims_nothing(run, log):
    _evidence(run)
    whole = score(run)["total"]
    if log is not None:
        (run / "qa.jsonl").write_text(log)
    assert score(run)["total"] == whole
    _fail_topic(run, "A3", "footprint-CR6.json")
    card = score(run)
    assert card["topics"]["A3"]["answered"] is None
    assert "no usable question log" in _rules(comparison([card])) and "Answer supplied" not in comparison([card])


def test_the_report_takes_the_number_of_replayed_checks_from_the_config(run):
    _evidence(run)
    total = sum(yaml.safe_load(CONFIG.read_text())["changes"].values())
    assert total == 65 and f"uses {total} replayed maintenance tests" in comparison([{**score(run), "profile": "expanded"}])
