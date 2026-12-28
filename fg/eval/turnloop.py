"""The one turn loop every kit-driven session runs under (design, build, maintain, review).

Each round sends ``state.next_message`` with one synchronous ``Harness.round`` call. A round that timed out or went
over budget ends the session as ``budget``; one that failed ends it as ``crashed``. Otherwise the reply is judged
(spec "When a session ends"): a reply with questions gets an answer and the session continues; a reply without
questions ends it as ``done`` if the policy's required file exists, and is nudged otherwise, at most MAX_NUDGES
times, then ``stalled``. A session that reaches MAX_ROUNDS rounds is ``stalled`` too.

A reply that the harness confirms was cut off at the reply limit, and did not recover from by itself, is neither judged
nor classified: the model is asked to continue. That is no nudge in the record, but both count towards MAX_NUDGES, and
the session's time and cost limits stay as they are. After the last of them, or when the context was full or the cause is
unclear, the session ends without another message: ``done`` if the required file exists, else ``stalled``.

The state is saved after every round, with the reply to send next, before that reply is sent: resuming is calling
``drive`` again with the saved state, which re-sends ``next_message`` (the interrupted round is sent once more).
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable

from fg.eval.config import Budget
from fg.eval.redact import scrub, scrub_obj
from fg.eval.simuser import (
    CONTINUE, DESIGN_NUDGE, NO_QUESTIONS, NUDGE, REVIEWER_NUDGE, Classification, compose_reply,
)
from fg.harness.types import RoundBudget, RoundResult, Session

MAX_QUESTION_ROUNDS = 5  # design session: rounds of questions the simulated user answers
MAX_NUDGES = 3  # per session, requests to continue after a cut-off included
MAX_ROUNDS = 20
EXCERPT_CHARS = 500


class SimuserFailed(Exception):
    """The simulated user could not classify (e.g. its own budget ran out, or two unreadable answers); ends the step as crashed."""


@dataclass
class LoopState:
    session: str
    started_at: float  # wall clock, for the record
    next_message: str | None  # sent by the next round; None once the session has an outcome
    harness_session_id: str | None = None
    rounds: int = 0
    nudges: int = 0
    continues: int = 0  # requests to continue after a reply was cut off
    cut_replies: int = 0  # replies cut off, those the harness recovered from itself included
    cost_usd: float = 0.0  # the harness session's cost so far
    question_rounds: int = 0  # design rounds whose questions were answered
    qa: list[dict] = field(default_factory=list)  # one entry per finished round
    questions: int = 0
    asked: list[str] = field(default_factory=list)
    late_questions: int = 0
    crash_reason: str | None = None
    # a finished round not yet judged (final_text, status, error, stop; scrubbed): saved before the simulated user is
    # asked, so a resume judges it instead of sending the same message again
    pending: dict | None = None
    worked_s: float = 0.0  # time spent in rounds: what the time budget counts, so a pause costs nothing

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> LoopState:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


class Policy:
    phase: str  # design | build | maintain | review
    required: str | None  # a file, relative to the work folder, that must exist for the session to be done
    nudge_text: str | None
    classified = True  # replies go to the simulated user

    def done(self, work: Path) -> bool:
        return self.required is None or (work / self.required).is_file()


class DesignPolicy(Policy):
    phase, required, nudge_text = "design", "docs/design.md", DESIGN_NUDGE


class BuildPolicy(Policy):
    phase, required, nudge_text = "build", "run.sh", NUDGE


class MaintainPolicy(Policy):
    phase, required, nudge_text = "maintain", None, None


class ReviewPolicy(Policy):
    phase, required, nudge_text, classified = "review", "rubric.yaml", REVIEWER_NUDGE, False


def drive(harness, s: Session, state: LoopState, policy: Policy, budget: Budget,
          classifier: Callable[[str, str], Classification | None], save: Callable[[LoopState], None],
          record: Callable[[int, list[dict]], None], answers: dict[str, str]) -> str:
    """Run the session until an outcome: done, budget, stalled or crashed. PodmanUnavailable propagates.

    ``record(k, items)`` gets each finished round's items (scrubbed; the kit's message first), k counting from 1.
    The caller starts and stops the session's container.
    """
    def on_session_id(sid: str) -> None:
        state.harness_session_id = s.harness_session_id = sid
        save(state)  # a kill mid-round can still resume the harness session

    while True:
        if state.pending is not None:  # resumed between a finished round and its judgement
            p = state.pending
            r = RoundResult([], p["final_text"], state.cost_usd, p["status"], state.harness_session_id, p["error"],
                            p.get("stop"))
            if _settle(r, state, policy, s.work, classifier, answers, save):
                return state.qa[-1]["outcome"]
            continue
        if state.next_message is None:  # resumed after the session already ended
            if state.qa and state.qa[-1].get("outcome"):
                return state.qa[-1]["outcome"]
            raise ValueError(f"session {state.session} has no message to send and no outcome")
        if state.rounds >= MAX_ROUNDS:  # recorded like any outcome, so a resume returns it
            if state.qa:
                state.qa[-1]["outcome"] = "stalled"
            state.next_message = None
            save(state)
            return "stalled"
        began = harness.now()
        deadline = None if budget.max_minutes is None else began + budget.max_minutes * 60 - state.worked_s
        try:
            r = harness.round(s, state.next_message,
                              RoundBudget(deadline, budget.max_cost_usd, prior_cost_usd=state.cost_usd), on_session_id)
        except BaseException:  # interrupted: its files stay, so its time counts
            state.worked_s += harness.now() - began
            save(state)
            raise
        state.worked_s += harness.now() - began
        state.rounds += 1
        state.cost_usd = r.session_cost_usd
        state.cut_replies += r.cut_replies
        if r.harness_session_id:
            state.harness_session_id = s.harness_session_id = r.harness_session_id
        record(state.rounds, scrub_obj(r.items)[0])
        state.pending = {"final_text": scrub(r.final_text)[0], "status": r.status,
                         "error": scrub(r.error)[0] if r.error else None, "stop": r.stop}
        save(state)  # the round is spent: a kill while it is judged must not send it again
        if _settle(r, state, policy, s.work, classifier, answers, save):
            return state.qa[-1]["outcome"]


def _settle(r: RoundResult, state: LoopState, policy: Policy, work: Path, classifier, answers, save) -> bool:
    """Judge a finished round and save the reply to send next (before it is sent); True if the session ended."""
    reply, outcome = _judge(r, state, policy, work, classifier, answers)
    state.next_message = reply
    state.pending = None
    save(state)  # before the reply is sent, and before the outcome is returned
    return outcome is not None


def _judge(r: RoundResult, state: LoopState, policy: Policy, work: Path, classifier, answers) -> tuple:
    """(reply, outcome) for a finished round, exactly one of them None; appends the round's qa entry."""
    c = None
    reply = outcome = None
    if r.status in ("timeout", "over_budget"):
        outcome = "budget"
    elif r.status != "ok":
        outcome = "crashed"
        state.crash_reason = scrub(r.error or "")[0] or "harness error"  # provider text
    elif r.stop == "length" and state.nudges + state.continues < MAX_NUDGES:
        reply = CONTINUE
        state.continues += 1
    elif r.stop in ("length", "context", "unclear"):  # final: the work counts as it stands, half a message is not read
        outcome = "done" if policy.done(work) else "stalled"
    elif policy.classified:
        try:
            c = _classify(classifier, r.final_text, policy.phase)
        except SimuserFailed as e:
            outcome = "crashed"
            state.crash_reason = scrub(str(e))[0] or "simulated user failed"
    if reply is None and outcome is None and c and c.questions:
        reply = _answer(c, state, policy.phase, answers)
    elif reply is None and outcome is None:
        if policy.done(work):
            outcome = "done"
        elif state.nudges + state.continues >= MAX_NUDGES or policy.nudge_text is None:
            outcome = "stalled"
        else:
            reply = policy.nudge_text
            state.nudges += 1
    entry, _ = scrub_obj({  # state.json and qa.jsonl must hold no provider secrets the agent printed
        "round": state.rounds,
        "status": r.status,
        "stop": r.stop,
        "phase": policy.phase,
        "excerpt": r.final_text[:EXCERPT_CHARS],
        "sha256": hashlib.sha256(r.final_text.encode()).hexdigest(),
        "classification": asdict(c) if c else None,
        "reply": reply,
        "outcome": outcome,
    })
    state.qa.append(entry)
    return reply, outcome


def _answer(c: Classification, state: LoopState, phase: str, answers: dict[str, str]) -> str:
    """The reply to questions; counts them. Design questions are answered for MAX_QUESTION_ROUNDS rounds, later
    ones and build ones are late; maintain questions are not counted."""
    if phase == "design" and state.question_rounds < MAX_QUESTION_ROUNDS:
        state.question_rounds += 1
        state.questions += len(c.questions)
        state.asked += [m for m in dict.fromkeys(q.match for q in c.questions if q.match) if m not in state.asked]
        return compose_reply(c, phase, answers, last_design_round=state.question_rounds == MAX_QUESTION_ROUNDS)
    if phase in ("design", "build"):
        state.late_questions += len(c.questions)
    return NO_QUESTIONS


def _classify(classifier, message: str, phase: str) -> Classification:
    for _ in range(2):  # an unparseable classification is retried once
        c = classifier(message, phase)
        if c is not None:
            return c
    raise SimuserFailed("the simulated user gave no readable answer twice, so nobody knows whether the model asked anything")
