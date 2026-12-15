import hashlib

import pytest

from fg.omnigent.config import Budget, Price
from fg.omnigent.simuser import (
    FALLBACK, MAINTAINER_NUDGE, NO_QUESTIONS, NUDGE, REVIEWER_NUDGE, Classification, Question, parse_answers,
)
from fg.omnigent.turnloop import (
    ASK_IN_TEXT, BuildPolicy, LoopState, MaintainPolicy, ReviewPolicy, SimuserFailed, drive,
)
from tests.test_omni_client import BUILDER, make

from tests.conftest import FIXTURE_PRIVATE

ANS = parse_answers(FIXTURE_PRIVATE / "task" / "answers.md")
PRICES = {"m": Price(input=1.0, output=1.0)}  # USD per million tokens
BIG = Budget(90, 15)


def C(*matches, finished=False):
    return Classification([Question(f"q{i}", m) for i, m in enumerate(matches)], finished)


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


def setup(turns, **state_kw):
    fake, c, clock = make()
    fake.script("fg-build-x", turns)
    sid = c.create_session(c.install_agent(BUILDER), "fg:x:1:build")
    c.send_message(sid, "prompt")
    state = LoopState(sid, clock(), **state_kw)
    return fake, c, clock, state


def run(c, clock, state, policy, classifier, budget=BIG, save=None, sleep=None):
    return drive(c, state, policy, budget, classifier, save or (lambda s: None), ANS, PRICES,
                 now=clock, sleep=sleep or clock.sleep)


def sent(fake, sid):
    """Texts of user messages sent to the session after the initial prompt."""
    return ["".join(x["text"] for x in b["data"]["content"])
            for s, b in fake.events if s == sid and b["type"] == "message"][1:]


def say(text, files=()):
    def turn(s, _):
        for f in files:
            s.write(f, "x")
        s.say(text)
    return turn


def test_happy_path_build():
    fake, c, clock, st = setup([say("Can two widgets share a colour?"),
                                say("All done.", files=["app.py", "run.sh"])])
    sim = Simuser(C("A2"), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [ANS["A2"]]
    assert [p for _, p in sim.calls] == ["design", "build"]
    assert st.asked == ["A2"] and st.questions == 1 and st.late_questions == 0 and st.nudges == 0
    assert st.phase == "build"
    q = st.qa[0]
    assert q["phase"] == "design" and q["reply"] == ANS["A2"]
    assert q["excerpt"] == "Can two widgets share a colour?"
    assert q["sha256"] == hashlib.sha256(b"Can two widgets share a colour?").hexdigest()
    assert q["classification"] == {"questions": [{"text": "q0", "match": "A2"}], "finished": False}
    assert len(st.qa) == 2 and st.qa[1]["reply"] is None


def test_build_phase_question_gets_fallback():
    fake, c, clock, st = setup([say("Which database?", files=["app.py"]),
                                say("Finished.", files=["run.sh"])])
    sim = Simuser(C(None), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [FALLBACK]
    assert st.late_questions == 1 and st.questions == 0 and st.asked == []


def test_finished_without_run_sh_is_nudged():
    fake, c, clock, st = setup([say("Done!", files=["app.py"]), say("Now done.", files=["run.sh"])])
    sim = Simuser(C(finished=True), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [NUDGE]


def test_nudges_then_stalled():
    fake, c, clock, st = setup([say("working")] * 4)
    sim = Simuser(*[C()] * 4)
    assert run(c, clock, st, BuildPolicy(), sim) == "stalled"
    assert sent(fake, st.session_id) == [NUDGE] * 3
    assert st.nudges == 3 and len(sim.calls) == 4 and len(st.qa) == 4


def test_reply_to_third_nudge_is_judged():
    fake, c, clock, st = setup([say("working")] * 3 + [say("done", files=["app.py", "run.sh"])])
    sim = Simuser(C(), C(), C(), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [NUDGE] * 3


def test_wall_budget_interrupts():
    fake, c, clock, st = setup([lambda s, _: s.stay_running()])
    assert run(c, clock, st, BuildPolicy(), no_simuser, budget=Budget(1, None)) == "budget"
    assert (st.session_id, {"type": "interrupt"}) in fake.events
    assert 60 < clock() - st.started_at <= 70


def test_cost_budget_interrupts():
    def turn(s, _):
        s.usage("m", input_tokens=2_000_000, cost=0.01)  # priced by the kit: $2; Omnigent's own figure: $0.01
        s.stay_running()
    fake, c, clock, st = setup([turn])
    assert run(c, clock, st, BuildPolicy(), no_simuser, budget=Budget(None, 1.0)) == "budget"
    assert (st.session_id, {"type": "interrupt"}) in fake.events
    assert clock() == st.started_at  # stopped on the first poll


def test_cost_under_budget_is_not_interrupted():
    def turn(s, _):
        s.usage("m", input_tokens=500_000, cost=50.0)  # total_cost_usd must be ignored
        s.write("app.py", "x")
        s.write("run.sh", "x")
        s.say("done")
    fake, c, clock, st = setup([turn])
    assert run(c, clock, st, BuildPolicy(), Simuser(C(finished=True)), budget=Budget(None, 1.0)) == "done"


def test_failed_session_is_crashed():
    fake, c, clock, st = setup([lambda s, _: s.fail("sandbox_error", "boom")])
    assert run(c, clock, st, BuildPolicy(), no_simuser) == "crashed"
    assert "boom" in st.crash_reason
    assert sent(fake, st.session_id) == []


def test_simuser_failure_crashes_step():
    fake, c, clock, st = setup([say("Question?")])
    sim = Simuser(SimuserFailed("simuser budget exceeded"))
    assert run(c, clock, st, BuildPolicy(), sim) == "crashed"
    assert st.crash_reason == "simuser budget exceeded"
    assert sent(fake, st.session_id) == []


def test_unparseable_classification_retried_then_nudged():
    fake, c, clock, st = setup([say("hmm"), say("done", files=["app.py", "run.sh"])])
    sim = Simuser(None, None, C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sim.calls[0] == sim.calls[1] == ("hmm", "design")
    assert sent(fake, st.session_id) == [NUDGE]
    assert st.qa[0]["classification"] == {"questions": [], "finished": False}


def test_retry_success_is_used():
    fake, c, clock, st = setup([say("Clash?"), say("done", files=["app.py", "run.sh"])])
    sim = Simuser(None, C("A2"), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [ANS["A2"]]


def test_initial_idle_is_not_a_turn_end():
    fake, c, clock, st = setup([lambda s, _: None])  # idle with only the user message

    def sleep(x):
        clock.sleep(x)
        if len(clock.slept) == 3:
            fake.session(st.session_id).say("done")

    sim = Simuser(C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim, sleep=sleep) == "done"
    assert len(clock.slept) == 3 and set(clock.slept) == {5}
    assert sim.calls == [("done", "maintain")]


def test_resource_event_after_prompt_is_not_a_turn_end():
    fake, c, clock, st = setup([lambda s, _: s.resource_event()])  # idle, and only a resource event after the prompt

    def sleep(x):
        clock.sleep(x)
        if len(clock.slept) == 3:
            fake.session(st.session_id).say("done")

    sim = Simuser(C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim, sleep=sleep) == "done"
    assert len(clock.slept) == 3 and sim.calls == [("done", "maintain")] and st.nudges == 0


def test_pending_inputs_is_running():
    def queued(s, _):
        s.say("done")
        s.pending_inputs = [{"id": "in_1"}]  # idle, but a message is queued: not a turn end
    fake, c, clock, st = setup([queued])

    def sleep(x):
        clock.sleep(x)
        if len(clock.slept) == 2:
            fake.session(st.session_id).pending_inputs = []

    sim = Simuser(C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim, sleep=sleep) == "done"
    assert len(clock.slept) == 2 and len(sim.calls) == 1


def test_wait_turn_ignores_resource_events():
    from fg.omnigent.turnloop import wait_turn

    fake, c, clock = make()
    sid = c.create_session(c.install_agent(BUILDER), "fg:doctor:x")  # starts idle with two resource events
    assert [i["type"] for i in fake.session(sid).items] == ["resource_event", "resource_event"]
    assert wait_turn(c, sid, 0, now=clock, sleep=clock.sleep, timeout_s=30) is None


def test_running_session_is_not_a_turn_end():
    fake, c, clock, st = setup([lambda s, _: (s.say("partial"), s.running_for(2))])
    sim = Simuser(C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim) == "done"
    assert len(sim.calls) == 1 and len(clock.slept) == 2


def test_error_item_ends_turn():
    fake, c, clock, st = setup([lambda s, _: s.items.append({"type": "error", "data": {"message": "x"}}),
                                say("done")])
    sim = Simuser(C(), C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [MAINTAINER_NUDGE]


def test_maintain_question_gets_no_questions_line():
    fake, c, clock, st = setup([say("Should I also refactor X?"), say("CR done.")])
    sim = Simuser(C("A1"), C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim) == "done"
    assert sent(fake, st.session_id) == [NO_QUESTIONS]
    assert [p for _, p in sim.calls] == ["maintain", "maintain"]
    assert st.qa[0]["phase"] == "maintain"


def test_review_policy_finishes_on_rubric_file():
    def write_rubric(s, _):
        s.write("rubric.yaml", "a: 1")
        s.say("Here is my review. Any questions?")
    fake, c, clock, st = setup([say("reading the code"), write_rubric])
    assert run(c, clock, st, ReviewPolicy(), no_simuser) == "done"
    assert sent(fake, st.session_id) == [REVIEWER_NUDGE]
    assert st.qa[0]["classification"] is None and st.qa[0]["phase"] == "review"


def test_state_saved_before_each_reply():
    fake, c, clock, st = setup([say("Clash?"), say("done", files=["app.py", "run.sh"])])
    saves = []

    def save(s):
        saves.append((s.items_seen, len(sent(fake, s.session_id)), len(s.qa)))

    assert run(c, clock, st, BuildPolicy(), Simuser(C("A2"), C(finished=True)), save=save) == "done"
    # turn 1: 2 resource events + user + assistant items seen, saved before the reply goes out
    assert (4, 0, 0) in saves and (4, 0, 1) in saves
    first_after_reply = next(i for i, x in enumerate(saves) if x[1] == 1)
    assert saves[first_after_reply][0] == 6  # turn 2 (reply + assistant) seen before handling


def test_resume_continues_counters():
    fake, c, clock, st0 = setup([say("still working")])
    st0.nudges, st0.questions, st0.asked = 3, 2, ["A1", "A3"]
    d = st0.to_dict()
    st = LoopState.from_dict(d)
    assert st == st0 and st.to_dict() == d
    assert run(c, clock, st, BuildPolicy(), Simuser(C())) == "stalled"
    assert sent(fake, st.session_id) == []
    assert st.nudges == 3


def test_state_roundtrip_includes_crash_reason():
    st = LoopState("s", 1.0, crash_reason="boom", simuser_session_id="u", qa=[{"phase": "design"}])
    assert LoopState.from_dict(st.to_dict()) == st
    assert st.to_dict()["crash_reason"] == "boom"



# -- fix round 1: resume of an unanswered turn, per-turn message, idle-is-turn-end --------------------------

def _crash_once(exc_after_call=False):
    """A send_message wrapper that raises OmnigentUnavailable once: before (or after) delivering."""
    from fg.omnigent.client import OmnigentUnavailable

    def wrap(real):
        armed = [True]

        def send(sid, text):
            if armed[0]:
                armed[0] = False
                if exc_after_call:
                    real(sid, text)
                raise OmnigentUnavailable("down")
            real(sid, text)
        return send
    return wrap


def test_resume_handles_saved_but_unclassified_turn():
    from fg.omnigent.client import OmnigentUnavailable
    fake, c, clock, st = setup([say("Clash?"), say("done", files=["app.py", "run.sh"])])
    saved = []
    sim = Simuser(OmnigentUnavailable("down"), C("A2"), C(finished=True))
    with pytest.raises(OmnigentUnavailable):
        run(c, clock, st, BuildPolicy(), sim, save=lambda s: saved.append(s.to_dict()))
    resumed = LoopState.from_dict(saved[-1])
    assert resumed.items_seen == 4 and resumed.qa == []  # 2 resource events, prompt, question
    assert run(c, clock, resumed, BuildPolicy(), sim, budget=Budget(1, None)) == "done"
    assert sent(fake, st.session_id) == [ANS["A2"]]
    assert sim.calls[1] == ("Clash?", "design")
    assert resumed.asked == ["A2"] and resumed.questions == 1


def test_resume_resends_reply_that_was_not_delivered():
    fake, c, clock, st = setup([say("Clash?"), say("done", files=["app.py", "run.sh"])])
    saved = []
    sim = Simuser(C("A2"), C(finished=True))
    c.send_message = _crash_once()(c.send_message)
    with pytest.raises(Exception):
        run(c, clock, st, BuildPolicy(), sim, save=lambda s: saved.append(s.to_dict()))
    resumed = LoopState.from_dict(saved[-1])
    assert resumed.qa[-1]["reply"] == ANS["A2"] and sent(fake, st.session_id) == []
    assert run(c, clock, resumed, BuildPolicy(), sim, budget=Budget(1, None)) == "done"
    assert sent(fake, st.session_id) == [ANS["A2"]]
    assert len(sim.calls) == 2  # the saved turn is not classified again
    assert resumed.questions == 1


def test_resume_does_not_resend_delivered_reply():
    fake, c, clock, st = setup([say("Clash?"), say("done", files=["app.py", "run.sh"])])
    saved = []
    sim = Simuser(C("A2"), C(finished=True))
    c.send_message = _crash_once(exc_after_call=True)(c.send_message)
    with pytest.raises(Exception):
        run(c, clock, st, BuildPolicy(), sim, save=lambda s: saved.append(s.to_dict()))
    assert sent(fake, st.session_id) == [ANS["A2"]]
    resumed = LoopState.from_dict(saved[-1])
    assert run(c, clock, resumed, BuildPolicy(), sim, budget=Budget(1, None)) == "done"
    assert sent(fake, st.session_id) == [ANS["A2"]]


def test_error_turn_after_question_uses_only_its_own_items():
    def err(s, _):
        s.items.append({"type": "error", "data": {"code": "tool_error", "message": "x"}})
    fake, c, clock, st = setup([say("Clash?"), err, say("done", files=["app.py", "run.sh"])])
    sim = Simuser(C("A2"), C(), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert sim.calls[1] == ("", "design")
    assert sent(fake, st.session_id) == [ANS["A2"], NUDGE]
    assert st.asked == ["A2"] and st.questions == 1


def test_trailing_function_call_output_ends_turn():
    def turn(s, _):
        s.say("let me check")
        s.call("bash", {"cmd": "ls"}, output="app.py")
    fake, c, clock, st = setup([turn])
    sim = Simuser(C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim, budget=Budget(1, None)) == "done"
    assert sim.calls == [("let me check", "maintain")]


def test_items_seen_covering_only_kit_messages_is_not_a_saved_turn():
    fake, c, clock, st = setup([lambda s, _: None], items_seen=1)  # caller already counted its own prompt

    def sleep(x):
        clock.sleep(x)
        if len(clock.slept) == 2:
            fake.session(st.session_id).say("done")

    sim = Simuser(C(finished=True))
    assert run(c, clock, st, MaintainPolicy(), sim, sleep=sleep) == "done"
    assert sim.calls == [("done", "maintain")]


def test_wait_turn_uses_turn_end_rule():
    from fg.omnigent.turnloop import last_assistant_text, wait_turn

    def slow(s, _):
        s.say("hello")
        s.running_for(2)
    fake, c, clock = make()
    fake.script("fg-build-x", [slow])
    sid = c.create_session(c.install_agent(BUILDER), "fg:x:1:simuser")
    c.send_message(sid, "classify")
    s = wait_turn(c, sid, 0, now=clock, sleep=clock.sleep)
    assert s["status"] == "idle" and last_assistant_text(s["items"]) == "hello"
    assert clock.slept == [5, 5]


def test_wait_turn_times_out():
    from fg.omnigent.turnloop import wait_turn

    fake, c, clock = make()
    fake.script("fg-build-x", [lambda s, _: s.stay_running()])
    sid = c.create_session(c.install_agent(BUILDER), "fg:x:1:simuser")
    c.send_message(sid, "classify")
    assert wait_turn(c, sid, 0, now=clock, sleep=clock.sleep, timeout_s=60) is None


def ask_tool(text):
    def turn(s, _):
        s.ask_tool(text)
    return turn


def resolved(fake, sid):
    return [b for s, b in fake.events if s == sid and b["type"] == "resolve"]


def test_question_tool_is_declined_and_agent_told_to_ask_in_text():
    fake, c, clock, st = setup([ask_tool("Too wide?"), say("Can two widgets share a colour?"),
                                say("All done.", files=["app.py", "run.sh"])])
    sim = Simuser(C(), C("A2"), C(finished=True))
    assert run(c, clock, st, BuildPolicy(), sim) == "done"
    assert [b["action"] for b in resolved(fake, st.session_id)] == ["decline"]
    assert sent(fake, st.session_id) == [ASK_IN_TEXT, ANS["A2"]]
    assert st.tool_questions == 1 and st.nudges == 1 and st.questions == 1


def test_question_tool_every_turn_stalls_after_max_nudges():
    fake, c, clock, st = setup([ask_tool("q?")] * 4)
    sim = Simuser(*[C()] * 4)
    assert run(c, clock, st, BuildPolicy(), sim) == "stalled"
    assert sent(fake, st.session_id) == [ASK_IN_TEXT] * 3
    assert st.tool_questions == 4 and len(resolved(fake, st.session_id)) == 4
