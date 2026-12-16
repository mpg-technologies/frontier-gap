import pytest

from fg.eval import simuser
from fg.eval.simuser import (
    DESIGN_NOW, FALLBACK, NO_QUESTIONS, Classification, Question, classify_request, compose_reply,
    parse_answers, parse_classification,
)

from tests.conftest import FIXTURE_PRIVATE, needs_private

ANS = parse_answers(FIXTURE_PRIVATE / "task" / "answers.md")


def C(*matches):
    return Classification([Question(f"q{i}", m) for i, m in enumerate(matches)])


def test_parse_answers_reads_all_five():
    assert sorted(ANS) == ["A1", "A2", "A3", "A4", "A5"]
    assert ANS["A2"] == "Placeholder answer two. They're fine."
    assert "`too_wide`" in ANS["A1"]


@needs_private
def test_real_answer_sheet_has_all_five():
    from fg.eval.simuser import ANSWERS_MD
    from fg import PRIVATE
    assert ANSWERS_MD != PRIVATE / "task" / "answers.md"  # the autouse placeholder is in effect
    assert sorted(parse_answers(PRIVATE / "task" / "answers.md")) == ["A1", "A2", "A3", "A4", "A5"]


def test_design_reply_is_verbatim_and_ordered():
    assert compose_reply(C("A3", "A1"), "design", ANS) == ANS["A1"] + "\n" + ANS["A3"]


def test_fallback_added_once_for_unmatched():
    r = compose_reply(C(None, None), "design", ANS)
    assert r == FALLBACK
    r = compose_reply(C("A2", None, None), "design", ANS)
    assert r.count(FALLBACK) == 1 and r.startswith(ANS["A2"])


def test_duplicate_match_answered_once():
    r = compose_reply(C("A4", "A4"), "design", ANS)
    assert r == ANS["A4"]


def test_reply_phases():
    assert compose_reply(C("A1", None), "design", ANS) == ANS["A1"] + "\n" + FALLBACK
    assert compose_reply(C("A1", None), "design", ANS, last_design_round=True) == \
        ANS["A1"] + "\n" + FALLBACK + "\n" + DESIGN_NOW
    assert compose_reply(C("A2"), "design", ANS, True) == ANS["A2"] + "\n" + DESIGN_NOW
    for phase in ("build", "maintain"):
        assert compose_reply(C("A1"), phase, ANS) == NO_QUESTIONS
        assert compose_reply(C("A1"), phase, ANS, last_design_round=True) == NO_QUESTIONS


def test_no_questions_returns_none():
    for phase in ("design", "build", "maintain"):
        assert compose_reply(C(), phase, ANS) is None
    assert compose_reply(C(), "design", ANS, last_design_round=True) is None


def test_removed_texts():
    assert not hasattr(simuser, "MAINTAINER_NUDGE") and not hasattr(simuser, "ASK_IN_TEXT")
    assert simuser.DESIGN_NOW == ("That was the last round of questions. Write docs/design.md now: decide anything "
                                  "still open and note the decision there.")
    assert simuser.DESIGN_NUDGE == "Write your design to docs/design.md, then reply."


def test_classification_without_finished_parses():
    assert parse_classification('{"questions": [{"text": "x", "match": "A1"}]}') == \
        Classification([Question("x", "A1")])
    assert parse_classification('{"questions": [], "finished": "yes"}') == Classification([])  # ignored


def test_parse_tolerates_fences_and_prose():
    raw = '{"questions": [{"text": "x", "match": "A2"}], "finished": false}'
    want = Classification([Question("x", "A2")])
    assert parse_classification(raw) == want
    assert parse_classification(f"```json\n{raw}\n```") == want
    assert parse_classification(f"Sure! Here you go: {raw} Hope that helps {{}}") == want
    assert parse_classification('{"questions": [{"text": "a}b", "match": null}], "finished": true}') == \
        Classification([Question("a}b", None)])


def test_parse_rejects_bad_match():
    assert parse_classification('{"questions": [{"text": "x", "match": "A9"}], "finished": false}') is None


def test_parse_rejects_garbage():
    assert parse_classification("no json") is None
    assert parse_classification('{"questions": [') is None
    assert parse_classification('{"questions": "x", "finished": false}') is None


def test_request_never_contains_answers():
    req = classify_request("Can two widgets share a colour?", "design")
    for a in ANS.values():
        assert a not in req
    assert "design" in req and "Can two widgets" in req
    assert "two widgets of the same colour" in req  # topics column present
    assert '"match"' in req
    assert "finished" not in req


def test_unknown_phase_raises():
    with pytest.raises(ValueError):
        compose_reply(C("A1"), "review", ANS)
    with pytest.raises(ValueError):
        compose_reply(C(), "Design", ANS)
    with pytest.raises(ValueError):
        classify_request("hi", "review")
