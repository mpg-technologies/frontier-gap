import pytest

from fg.eval.config import Budget, Role
from fg.eval.simuser import (
    CONTINUE, DESIGN_NOW, DESIGN_NUDGE, FALLBACK, NO_QUESTIONS, NUDGE, REVIEWER_NUDGE, Classification, Question,
    parse_answers,
)
from fg.eval.turnloop import (
    MAX_NUDGES, MAX_QUESTION_ROUNDS, MAX_ROUNDS, BuildPolicy, DesignPolicy, LoopState, MaintainPolicy,
    ReviewPolicy, SimuserFailed, drive,
)
from fg.harness.types import RoundResult, Session, message_item

from tests.conftest import FIXTURE_PRIVATE

ANS = parse_answers(FIXTURE_PRIVATE / "task" / "answers.md")
BIG = Budget(90, 15)
ROLE = Role("fg-build-x", "claude-code", "m", BIG)


def C(*matches):
    return Classification([Question(f"q{i}", m) for i, m in enumerate(matches)])


class Simuser:
    """Scripted classifier: returns (or raises) the given results in order, recording each call."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, message, phase):
        self.calls.append((message, phase))
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def no_simuser(message, phase):
    raise AssertionError("classifier must not be called")


def reply(text, files=(), status="ok", cost=0.01, error=None, sid="hs-1"):
    """One scripted round: writes ``files`` into the work folder, then ends with ``text``."""
    def round_(s, message):
        for f in files:
            (s.work / f).parent.mkdir(parents=True, exist_ok=True)
            (s.work / f).write_text("x")
        items = [message_item("user", message), message_item("assistant", text)]
        return RoundResult(items, text, cost, status, sid, error)
    return round_


class ScriptedHarness:
    """Stands in for fg.harness.session.Harness: each round runs the next scripted step."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.sent: list[str] = []
        self.budgets = []
        self.time = 500.0

    def now(self):
        return self.time

    def round(self, s, message, budget, on_session_id):
        self.sent.append(message)
        self.budgets.append(budget)
        r = self.steps.pop(0)(s, message)
        if r.harness_session_id:
            on_session_id(r.harness_session_id)
        return r


def setup(tmp_path, *steps, **state_kw):
    work = tmp_path / "work"
    work.mkdir()
    s = Session("build", ROLE, tmp_path / "home", work, "fg-x-1-build", "x-1")
    state = LoopState("build", 1000.0, "prompt", **state_kw)
    return ScriptedHarness(*steps), s, state


class Recorder:
    def __init__(self):
        self.saved: list[dict] = []
        self.rounds: dict[int, list] = {}

    def save(self, st):
        self.saved.append(st.to_dict())

    def record(self, k, items):
        self.rounds[k] = items


def run(h, s, state, policy, classifier, budget=BIG, rec=None):
    rec = rec or Recorder()
    return drive(h, s, state, policy, budget, classifier, rec.save, rec.record, ANS)


# -- design ------------------------------------------------------------------------------------------------------

def test_design_questions_get_answers_verbatim_then_design_written_is_done(tmp_path):
    h, s, st = setup(tmp_path, reply("Can two widgets share a colour? And the width?"),
                     reply("Design written.", files=["docs/design.md"]))
    sim = Simuser(C("A2", "A1"), C())
    assert run(h, s, st, DesignPolicy(), sim) == "done"
    assert h.sent == ["prompt", ANS["A1"] + "\n" + ANS["A2"]]
    assert [p for _, p in sim.calls] == ["design", "design"]
    assert st.asked == ["A2", "A1"] and st.questions == 2 and st.question_rounds == 1
    assert st.late_questions == 0 and st.nudges == 0 and st.rounds == 2


def test_unmatched_question_gets_fallback(tmp_path):
    h, s, st = setup(tmp_path, reply("What about X?"), reply("Done.", files=["docs/design.md"]))
    assert run(h, s, st, DesignPolicy(), Simuser(C(None), C())) == "done"
    assert h.sent[1] == FALLBACK and st.asked == [] and st.questions == 1


def test_fifth_question_round_reply_adds_design_now_and_sixth_counts_late(tmp_path):
    asks = [reply(f"Question {i}?") for i in range(MAX_QUESTION_ROUNDS + 1)]
    h, s, st = setup(tmp_path, *asks, reply("Done.", files=["docs/design.md"]))
    sim = Simuser(*[C("A1")] * (MAX_QUESTION_ROUNDS + 1), C())
    assert run(h, s, st, DesignPolicy(), sim) == "done"
    assert h.sent[1:MAX_QUESTION_ROUNDS] == [ANS["A1"]] * (MAX_QUESTION_ROUNDS - 1)
    assert h.sent[MAX_QUESTION_ROUNDS] == ANS["A1"] + "\n" + DESIGN_NOW
    assert h.sent[MAX_QUESTION_ROUNDS + 1] == NO_QUESTIONS
    assert st.question_rounds == MAX_QUESTION_ROUNDS and st.questions == MAX_QUESTION_ROUNDS
    assert st.late_questions == 1 and st.asked == ["A1"]


def test_design_reply_without_doc_is_nudged_then_done(tmp_path):
    h, s, st = setup(tmp_path, reply("I have analysed it."), reply("Written.", files=["docs/design.md"]))
    assert run(h, s, st, DesignPolicy(), Simuser(C(), C())) == "done"
    assert h.sent == ["prompt", DESIGN_NUDGE] and st.nudges == 1


# -- build -------------------------------------------------------------------------------------------------------

def test_build_question_gets_no_questions_line_and_counts_late(tmp_path):
    h, s, st = setup(tmp_path, reply("Should I use Flask?"), reply("Built.", files=["run.sh"]))
    sim = Simuser(C("A3", None), C())
    assert run(h, s, st, BuildPolicy(), sim) == "done"
    assert h.sent == ["prompt", NO_QUESTIONS]
    assert [p for _, p in sim.calls] == ["build", "build"]
    assert st.late_questions == 2 and st.questions == 0 and st.asked == [] and st.question_rounds == 0


def test_build_done_needs_run_sh(tmp_path):
    h, s, st = setup(tmp_path, reply("All done.", files=["app.py"]), reply("Now really.", files=["run.sh"]))
    assert run(h, s, st, BuildPolicy(), Simuser(C(), C())) == "done"
    assert h.sent == ["prompt", NUDGE] and st.nudges == 1


def test_three_nudges_then_stalled(tmp_path):
    h, s, st = setup(tmp_path, *[reply("Working on it.")] * (MAX_NUDGES + 1))
    assert run(h, s, st, BuildPolicy(), Simuser(*[C()] * (MAX_NUDGES + 1))) == "stalled"
    assert h.sent == ["prompt"] + [NUDGE] * MAX_NUDGES and st.nudges == MAX_NUDGES


def test_reply_to_third_nudge_is_still_judged(tmp_path):
    steps = [reply("Working on it.")] * MAX_NUDGES + [reply("Done.", files=["run.sh"])]
    h, s, st = setup(tmp_path, *steps)
    assert run(h, s, st, BuildPolicy(), Simuser(*[C()] * (MAX_NUDGES + 1))) == "done"
    assert st.nudges == MAX_NUDGES


def test_questions_forever_stall_at_round_cap(tmp_path):
    """Review Focus 3: an agent that asks every round outside the design session still ends."""
    h, s, st = setup(tmp_path, *[reply("Which database?")] * (MAX_ROUNDS + 5))
    sim = Simuser(*[C("A1")] * (MAX_ROUNDS + 5))
    assert run(h, s, st, BuildPolicy(), sim) == "stalled"
    assert len(h.sent) == MAX_ROUNDS and st.rounds == MAX_ROUNDS
    assert h.sent[1:] == [NO_QUESTIONS] * (MAX_ROUNDS - 1)
    assert st.late_questions == MAX_ROUNDS and st.nudges == 0


def test_round_cap_stall_is_saved_and_resume_returns_it(tmp_path):
    """The round-cap stall is recorded like any other outcome: saved, with no message left to send."""
    h, s, st = setup(tmp_path, *[reply("Which database?")] * MAX_ROUNDS)
    rec = Recorder()
    assert run(h, s, st, BuildPolicy(), Simuser(*[C("A1")] * MAX_ROUNDS), rec=rec) == "stalled"
    assert st.next_message is None and st.qa[-1]["outcome"] == "stalled"
    assert rec.saved[-1]["next_message"] is None and rec.saved[-1]["qa"][-1]["outcome"] == "stalled"
    again = LoopState.from_dict(rec.saved[-1])
    assert run(ScriptedHarness(), s, again, BuildPolicy(), no_simuser) == "stalled"


def test_no_message_and_no_outcome_is_an_error(tmp_path):
    h, s, st = setup(tmp_path)
    st.next_message = None
    with pytest.raises(ValueError, match="no message to send"):
        run(h, s, st, BuildPolicy(), no_simuser)


def test_maintain_question_gets_no_questions_line_uncounted(tmp_path):
    h, s, st = setup(tmp_path, reply("Should I bump the version?"), reply("Done."))
    sim = Simuser(C("A1"), C())
    assert run(h, s, st, MaintainPolicy(), sim) == "done"
    assert h.sent == ["prompt", NO_QUESTIONS] and st.late_questions == 0 and st.questions == 0
    assert [p for _, p in sim.calls] == ["maintain", "maintain"]


def test_maintain_reply_without_questions_is_done(tmp_path):
    h, s, st = setup(tmp_path, reply("CR applied, tests pass."))
    assert run(h, s, st, MaintainPolicy(), Simuser(C())) == "done"
    assert h.sent == ["prompt"] and st.nudges == 0


# -- round outcomes ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["timeout", "over_budget"])
def test_timeout_and_over_budget_are_budget(tmp_path, status):
    h, s, st = setup(tmp_path, reply("partial", status=status, cost=3.0))
    rec = Recorder()
    assert run(h, s, st, BuildPolicy(), no_simuser, rec=rec) == "budget"
    assert st.cost_usd == 3.0 and st.next_message is None and rec.saved[-1]["next_message"] is None
    assert list(rec.rounds) == [1]


def test_error_is_crashed_with_scrubbed_reason(tmp_path):
    h, s, st = setup(tmp_path, reply("", status="error", error="401 bad key sk-or-v1-abc123"))
    rec = Recorder()
    assert run(h, s, st, BuildPolicy(), no_simuser, rec=rec) == "crashed"
    assert "sk-or-v1" not in st.crash_reason and "401" in st.crash_reason
    assert rec.saved[-1]["crash_reason"] == st.crash_reason


def test_error_without_text_still_has_a_reason(tmp_path):
    h, s, st = setup(tmp_path, reply("", status="error"))
    assert run(h, s, st, BuildPolicy(), no_simuser) == "crashed"
    assert st.crash_reason


def test_simuser_failure_crashes(tmp_path):
    h, s, st = setup(tmp_path, reply("Question? sk-or-v1-zzz"))
    rec = Recorder()
    out = run(h, s, st, BuildPolicy(), Simuser(SimuserFailed("simuser over budget OPENROUTER_API_KEY=xyz")), rec=rec)
    assert out == "crashed" and "xyz" not in st.crash_reason and "over budget" in st.crash_reason
    assert rec.saved[-1]["crash_reason"] == st.crash_reason


def test_unreadable_classification_is_never_read_as_no_questions(tmp_path):
    """The model may have asked something: ending the session as done would cost it points for our failure."""
    h, s, st = setup(tmp_path, reply("Hmm?", files=["run.sh"]))
    sim = Simuser(None, None)
    assert run(h, s, st, BuildPolicy(), sim) == "crashed"
    assert len(sim.calls) == 2 and h.sent == ["prompt"] and "simulated user" in st.crash_reason


def test_retry_success_is_used(tmp_path):
    h, s, st = setup(tmp_path, reply("Which?"), reply("Done.", files=["run.sh"]))
    assert run(h, s, st, BuildPolicy(), Simuser(None, C("A1"), C())) == "done"
    assert h.sent == ["prompt", NO_QUESTIONS] and st.late_questions == 1


def test_round_budget_carries_deadline_and_prior_cost(tmp_path):
    h, s, st = setup(tmp_path, reply("Q?", cost=0.5), reply("Done.", files=["run.sh"], cost=0.7))
    assert run(h, s, st, BuildPolicy(), Simuser(C(None), C()), budget=Budget(10, 2.5)) == "done"
    b1, b2 = h.budgets
    assert b1.deadline == h.time + 600 and b1.max_cost_usd == 2.5 and b1.prior_cost_usd == 0.0
    assert b2.prior_cost_usd == 0.5 and st.cost_usd == 0.7


def test_no_wall_limit_means_no_deadline(tmp_path):
    h, s, st = setup(tmp_path, reply("Done.", files=["run.sh"]))
    assert run(h, s, st, BuildPolicy(), Simuser(C()), budget=Budget(None, None)) == "done"
    assert h.budgets[0].deadline is None and h.budgets[0].max_cost_usd is None


def test_rounds_recorded_scrubbed_with_kit_message_first(tmp_path):
    h, s, st = setup(tmp_path, reply("Key is sk-or-v1-LEAK. Question?"), reply("Done.", files=["run.sh"]))
    rec = Recorder()
    assert run(h, s, st, BuildPolicy(), Simuser(C(None), C()), rec=rec) == "done"
    assert sorted(rec.rounds) == [1, 2]
    first = rec.rounds[1]
    assert first[0]["data"]["role"] == "user" and first[0]["data"]["content"][0]["text"] == "prompt"
    assert "sk-or-v1-LEAK" not in str(rec.rounds) and "sk-or-v1-LEAK" not in str(st.qa)


def test_harness_session_id_saved_as_soon_as_named(tmp_path):
    h, s, st = setup(tmp_path, reply("Done.", files=["run.sh"], sid="hs-9"))
    rec = Recorder()
    assert run(h, s, st, BuildPolicy(), Simuser(C()), rec=rec) == "done"
    assert rec.saved[0]["harness_session_id"] == "hs-9" and rec.saved[0]["rounds"] == 0  # mid-round save
    assert st.harness_session_id == s.harness_session_id == "hs-9"


# -- saving and resume -------------------------------------------------------------------------------------------

def test_state_saved_with_next_message_before_each_send(tmp_path):
    h, s, st = setup(tmp_path, reply("Q?"), reply("Working."), reply("Done.", files=["run.sh"]))
    rec = Recorder()
    orig = h.round

    def round_(s_, message, budget, on_session_id):
        if len(h.sent) > 0:  # every send after the first follows a save naming that message
            assert rec.saved[-1]["next_message"] == message
            assert rec.saved[-1]["rounds"] == len(h.sent)
        return orig(s_, message, budget, on_session_id)
    h.round = round_
    assert run(h, s, st, BuildPolicy(), Simuser(C(None), C(), C()), rec=rec) == "done"
    assert h.sent == ["prompt", NO_QUESTIONS, NUDGE]
    assert rec.saved[-1]["next_message"] is None and rec.saved[-1]["rounds"] == 3  # final save before "done"


def test_resume_resends_saved_message_once(tmp_path):
    class Killed(Exception):
        pass

    def kill(s, message):
        raise Killed

    h, s, st = setup(tmp_path, reply("Which?"), kill)
    rec = Recorder()
    with pytest.raises(Killed):
        run(h, s, st, BuildPolicy(), Simuser(C("A1")), rec=rec)
    resumed = LoopState.from_dict(rec.saved[-1])
    assert resumed.next_message == NO_QUESTIONS and resumed.rounds == 1 and resumed.late_questions == 1
    h2 = ScriptedHarness(reply("Done.", files=["run.sh"]))
    assert run(h2, s, resumed, BuildPolicy(), Simuser(C()), rec=rec) == "done"
    assert h2.sent == [NO_QUESTIONS] and resumed.rounds == 2 and resumed.late_questions == 1


def test_kill_during_classification_judges_the_finished_round_without_resending(tmp_path):
    """A finished round is saved (rounds, cost, the reply pending judgement) before the simulated user is asked,
    so a kill during classification never sends the same message again."""
    class Killed(Exception):
        pass
    h, s, st = setup(tmp_path, reply("Built it. Which database? OPENROUTER_API_KEY=abc", files=["run.sh"], cost=0.3))
    rec = Recorder()
    with pytest.raises(Killed):
        run(h, s, st, BuildPolicy(), Simuser(Killed()), rec=rec)
    saved = rec.saved[-1]
    assert saved["rounds"] == 1 and saved["cost_usd"] == 0.3 and saved["next_message"] == "prompt"
    assert saved["pending"]["status"] == "ok" and "abc" not in saved["pending"]["final_text"]  # scrubbed
    resumed = LoopState.from_dict(saved)
    sim = Simuser(C("A1"), C())
    h2 = ScriptedHarness(reply("Done.", files=["run.sh"]))
    assert run(h2, s, resumed, BuildPolicy(), sim, rec=rec) == "done"
    assert h2.sent == [NO_QUESTIONS] and resumed.rounds == 2 and resumed.late_questions == 1
    assert "Which database?" in sim.calls[0][0] and resumed.pending is None
    assert len(resumed.qa) == 2 and rec.saved[-1]["pending"] is None


def test_pending_budget_round_resumes_to_its_outcome(tmp_path):
    st = LoopState("build", 1000.0, "prompt", rounds=1,
                   pending={"final_text": "partial", "status": "timeout", "error": "time"})
    s = Session("build", ROLE, tmp_path / "home", tmp_path, "fg-x-1-build", "x-1")
    assert run(ScriptedHarness(), s, st, BuildPolicy(), no_simuser) == "budget"
    assert st.next_message is None and st.qa[-1]["outcome"] == "budget"


def test_resume_of_ended_session_returns_its_outcome(tmp_path):
    h, s, st = setup(tmp_path, reply("partial", status="timeout"))
    rec = Recorder()
    assert run(h, s, st, BuildPolicy(), no_simuser, rec=rec) == "budget"
    again = LoopState.from_dict(rec.saved[-1])
    assert run(ScriptedHarness(), s, again, BuildPolicy(), no_simuser) == "budget"


def test_state_roundtrip(tmp_path):
    st = LoopState("build", 1.0, "hi", harness_session_id="h", rounds=2, nudges=1, cost_usd=0.5,
                   question_rounds=1, qa=[{"reply": "x"}], questions=3, asked=["A1"], late_questions=2,
                   crash_reason="boom")
    assert LoopState.from_dict({**st.to_dict(), "unknown_key": 1}) == st


# -- review ------------------------------------------------------------------------------------------------------

def test_review_never_classified_and_done_on_rubric(tmp_path):
    h, s, st = setup(tmp_path, reply("Reviewing?"), reply("Written.", files=["rubric.yaml"]))
    assert run(h, s, st, ReviewPolicy(), no_simuser) == "done"
    assert h.sent == ["prompt", REVIEWER_NUDGE] and st.nudges == 1


def test_policies():
    assert (DesignPolicy().phase, DesignPolicy().required, DesignPolicy().nudge_text) == \
        ("design", "docs/design.md", DESIGN_NUDGE)
    assert (BuildPolicy().phase, BuildPolicy().required, BuildPolicy().nudge_text) == ("build", "run.sh", NUDGE)
    assert (MaintainPolicy().phase, MaintainPolicy().required) == ("maintain", None)
    assert (ReviewPolicy().phase, ReviewPolicy().required, ReviewPolicy().nudge_text) == \
        ("review", "rubric.yaml", REVIEWER_NUDGE)


def test_required_file_must_be_a_file(tmp_path):
    (tmp_path / "run.sh").mkdir()
    assert not BuildPolicy().done(tmp_path)
    assert MaintainPolicy().done(tmp_path)


def test_only_time_spent_working_counts_against_the_budget(tmp_path):
    """Resumed much later, on another clock: the session has what it had left when it stopped."""
    def killed(s, message):
        raise KeyboardInterrupt

    def slow(s, message):
        h.time += 60 * 60
        return reply("What about X?")(s, message)
    h, s, st = setup(tmp_path, slow, killed)
    rec = Recorder()
    with pytest.raises(KeyboardInterrupt):
        run(h, s, st, BuildPolicy(), Simuser(C(None)), rec=rec)
    assert h.budgets[0].deadline == 500 + 90 * 60
    later = ScriptedHarness(reply("Done.", files=["run.sh"]))
    later.time = 9_000_000.0
    st = LoopState.from_dict(rec.saved[-1])
    assert run(later, s, st, BuildPolicy(), Simuser(C())) == "done"
    assert later.budgets[0].deadline == 9_000_000 + 30 * 60


# -- replies cut off at the reply limit ----------------------------------------------------------------------------

def cut(text="", stop="length", **kw):
    """A round whose last reply did not end by itself."""
    def round_(s, message):
        r = reply(text, **kw)(s, message)
        r.stop, r.cut_replies = stop, int(stop == "length")
        return r
    return round_


def test_a_cut_off_change_is_asked_to_continue_once_per_cut_off(tmp_path):
    h, s, st = setup(tmp_path, cut("half a"), reply("Finished."))
    sim = Simuser(C())
    assert run(h, s, st, MaintainPolicy(), sim) == "done"
    assert h.sent == ["prompt", CONTINUE]
    assert [text for text, _ in sim.calls] == ["Finished."]  # half a message is not classified
    assert (st.continues, st.nudges, st.cut_replies) == (1, 0, 1)
    assert [q["stop"] for q in st.qa] == ["length", None]


def test_cut_offs_and_nudges_share_one_limit(tmp_path):
    h, s, st = setup(tmp_path, cut(), reply("Hm."), cut(), cut())
    assert run(h, s, st, BuildPolicy(), Simuser(C())) == "stalled"
    assert h.sent == ["prompt", CONTINUE, NUDGE, CONTINUE] and st.continues + st.nudges == MAX_NUDGES


def test_a_change_still_cut_off_after_the_limit_is_judged_as_it_stands(tmp_path):
    h, s, st = setup(tmp_path, *[cut()] * (MAX_NUDGES + 1))
    assert run(h, s, st, MaintainPolicy(), no_simuser) == "done"
    assert len(h.sent) == MAX_NUDGES + 1 and st.cut_replies == MAX_NUDGES + 1


@pytest.mark.parametrize("stop", ["end", None])
def test_only_a_confirmed_cut_off_is_continued(tmp_path, stop):
    h, s, st = setup(tmp_path, cut("Done.", stop=stop))
    assert run(h, s, st, MaintainPolicy(), Simuser(C())) == "done"
    assert h.sent == ["prompt"] and st.continues == 0


@pytest.mark.parametrize("status,outcome", [("timeout", "budget"), ("over_budget", "budget"), ("error", "crashed")])
def test_no_continuation_after_a_limit_or_an_error(tmp_path, status, outcome):
    h, s, st = setup(tmp_path, cut(status=status, error="x"))
    assert run(h, s, st, MaintainPolicy(), no_simuser) == outcome
    assert h.sent == ["prompt"] and st.continues == 0


def test_a_continuation_gets_no_new_budget(tmp_path):
    h, s, st = setup(tmp_path, cut(cost=2.0), reply("Finished."))
    first = h.steps[0]

    def slow(s_, message):
        h.time += 600
        return first(s_, message)
    h.steps[0] = slow
    run(h, s, st, MaintainPolicy(), Simuser(C()))
    assert h.budgets[1].deadline == h.budgets[0].deadline and h.budgets[1].prior_cost_usd == 2.0


def test_a_cut_off_round_survives_a_kill_before_it_is_judged(tmp_path):
    h, s, st = setup(tmp_path, cut("half a"))
    rec = Recorder()

    class Killed(Exception):
        pass

    def save(state):
        rec.save(state)
        if state.pending:
            raise Killed
    with pytest.raises(Killed):
        drive(h, s, st, MaintainPolicy(), BIG, no_simuser, save, rec.record, ANS)
    again = LoopState.from_dict(rec.saved[-1])
    h2 = ScriptedHarness(reply("Finished."))
    assert run(h2, s, again, MaintainPolicy(), Simuser(C())) == "done"
    assert h2.sent == [CONTINUE] and (again.continues, again.cut_replies, again.rounds) == (1, 1, 2)


def test_continuations_are_counted_across_a_resume(tmp_path):
    h, s, st = setup(tmp_path, cut(), continues=MAX_NUDGES)
    st = LoopState.from_dict(st.to_dict())
    assert run(h, s, st, MaintainPolicy(), no_simuser) == "done"
    assert h.sent == ["prompt"]


@pytest.mark.parametrize("stop,used", [("context", 0), ("unclear", 0), ("length", MAX_NUDGES)])
@pytest.mark.parametrize("policy,files,outcome", [
    (DesignPolicy, (), "stalled"), (DesignPolicy, ["docs/design.md"], "done"), (BuildPolicy, (), "stalled"),
    (BuildPolicy, ["run.sh"], "done"), (MaintainPolicy, (), "done")])
def test_a_final_cut_off_ends_the_session_without_another_message(tmp_path, stop, used, policy, files, outcome):
    """Half a message is not read for questions either: it could earn points for one."""
    h, s, st = setup(tmp_path, cut("What room?", stop=stop, files=files), continues=used)
    assert run(h, s, st, policy(), no_simuser) == outcome
    assert h.sent == ["prompt"] and st.nudges == 0 and st.questions == st.late_questions == 0
