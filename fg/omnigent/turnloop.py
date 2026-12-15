"""The one turn loop every kit-driven Omnigent session runs under (build, maintain, review).

Every combination is handled by the same rules. A turn ends when the session is idle, has no pending inputs, and
has new conversation output since the last handled turn: any item of a type in CONVERSATION_TYPES that is not a
user message (every user message is one the kit sent). The newest item may be of any of those types (a turn can
end on a tool output). Other item types, such as the live server's ``resource_event`` (a sandbox terminal created
or deleted), are bookkeeping and never end a turn. Each ended turn gets a kit-written reply, a nudge, or an
outcome.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass, field, fields
from typing import Callable, Protocol

from fg.omnigent.config import Budget, Price, cost_usd
from fg.omnigent.redact import scrub, scrub_obj
from fg.omnigent.simuser import (
    MAINTAINER_NUDGE, NUDGE, REVIEWER_NUDGE, Classification, compose_reply,
)
from fg.omnigent.workspace import has_code, list_files

MAX_NUDGES = 3
# Sent after the kit declined a question-tool call (claude-sdk's AskUserQuestion is an elicitation nobody answers).
ASK_IN_TEXT = ("Your question tool is not connected here, so nobody saw those questions. "
               "Ask them as plain text in your reply instead.")
EXCERPT_CHARS = 500
# Item types that are conversation (allowlist): messages, tool calls and their outputs, reasoning, and errors
# (a turn that fails ends on an error item). Anything else, e.g. "resource_event", is ignored for turn ends.
CONVERSATION_TYPES = frozenset({"message", "function_call", "function_call_output", "reasoning", "error"})


class SimuserFailed(Exception):
    """The simulated user could not classify (e.g. its own budget ran out); ends the step as crashed."""


@dataclass
class LoopState:
    session_id: str
    started_at: float
    nudges: int = 0
    phase: str = "design"
    items_seen: int = 0
    turn_from: int = 0  # items_seen before the turn being handled: the turn's own items are [turn_from:items_seen]
    qa: list[dict] = field(default_factory=list)
    questions: int = 0
    asked: list[str] = field(default_factory=list)
    late_questions: int = 0
    simuser_session_id: str | None = None
    crash_reason: str | None = None
    tool_questions: int = 0  # question-tool calls (elicitations) the kit declined
    declined: bool = False  # the turn being waited on had a question-tool call declined

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> LoopState:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


class Policy(Protocol):
    kind: str  # build | maintain | review
    nudge_text: str

    def is_finished(self, client, state: LoopState, c: Classification | None) -> bool: ...


class BuildPolicy:
    kind, nudge_text = "build", NUDGE

    def is_finished(self, client, state, c):
        return bool(c and c.finished) and "run.sh" in list_files(client, state.session_id)


class MaintainPolicy:
    kind, nudge_text = "maintain", MAINTAINER_NUDGE

    def is_finished(self, client, state, c):
        return bool(c and c.finished)


class ReviewPolicy:
    kind, nudge_text = "review", REVIEWER_NUDGE

    def is_finished(self, client, state, c):
        return "rubric.yaml" in list_files(client, state.session_id)


def _text(item: dict) -> str:
    return "".join(c.get("text", "") for c in (item.get("data") or {}).get("content") or [])


def _is_assistant(item: dict) -> bool:
    return item.get("type") == "message" and (item.get("data") or {}).get("role") == "assistant"


def _is_user(item: dict) -> bool:
    return item.get("type") == "message" and (item.get("data") or {}).get("role") == "user"


def _is_output(item: dict) -> bool:
    """Conversation output from the agent: a conversation item that is not one of the kit's own user messages."""
    return item.get("type") in CONVERSATION_TYPES and not _is_user(item)


def _turn_ended(session: dict, new_items: list[dict]) -> bool:
    """Idle, nothing queued, and new conversation output (see the module docstring)."""
    return session.get("status") == "idle" and not session.get("pending_inputs") \
        and any(_is_output(i) for i in new_items)


def _turn_message(turn_items: list[dict]) -> str:
    """The turn's last assistant message, '' if the turn produced none (e.g. it ended in an error)."""
    return next((_text(i) for i in reversed(turn_items) if _is_assistant(i)), "")


def last_assistant_text(items: list[dict]) -> str:
    """The last assistant message among ``items``, '' if there is none."""
    return _turn_message(items)


def wait_turn(client, session_id: str, since: int, now=time.time, sleep=time.sleep, poll_s: float = 5,
              timeout_s: float = 600) -> dict | None:
    """Poll until the turn after item ``since`` ends (same rule as drive) or the session fails.

    Returns the session, or None if neither happens within ``timeout_s``.
    """
    deadline = now() + timeout_s
    while True:
        s = client.get_session(session_id)
        if s.get("status") == "failed" or _turn_ended(s, (s.get("items") or [])[since:]):
            return s
        if now() >= deadline:
            return None
        sleep(poll_s)


def _over_budget(session: dict, state: LoopState, budget: Budget, prices: dict[str, Price], t: float) -> bool:
    if budget.max_minutes is not None and t - state.started_at > budget.max_minutes * 60:
        return True
    return budget.max_cost_usd is not None and cost_usd(session.get("usage_by_model"), prices) > budget.max_cost_usd


def _phase(client, state: LoopState, policy: Policy) -> str:
    if policy.kind != "build":
        return policy.kind  # "maintain"; "review" never reaches the simulated user
    if state.phase == "design" and has_code(client, state.session_id):
        return "build"
    return state.phase


def _classify(classifier, message: str, phase: str) -> Classification:
    for _ in range(2):  # an unparseable classification is retried once
        c = classifier(message, phase)
        if c is not None:
            return c
    return Classification([], False)


def drive(client, state: LoopState, policy: Policy, budget: Budget,
          classifier: Callable[[str, str], Classification | None], save: Callable[[LoopState], None],
          answers: dict[str, str], prices: dict[str, Price], now=time.time, sleep=time.sleep,
          poll_s: float = 5) -> str:
    """Run the session until an outcome: done, budget, stalled or crashed. OmnigentUnavailable propagates.

    A resumed state is reattached: a turn saved but not yet handled is handled again, and a reply saved but not
    delivered (no user item after the turn) is sent again.
    """
    first = True
    while True:
        s = client.get_session(state.session_id)
        if s.get("status") == "failed":
            err = s.get("last_task_error")
            if isinstance(err, dict):
                err = ": ".join(str(err[k]) for k in ("code", "message") if err.get(k))
            state.crash_reason = scrub(str(err))[0] if err else "session failed"  # provider text
            save(state)
            return "crashed"
        if _over_budget(s, state, budget, prices, now()):
            client.interrupt(state.session_id)
            save(state)
            return "budget"
        _decline_elicitations(client, state, s, save)
        items = s.get("items") or []
        outcome = None
        if first and _unhandled(state, items):
            outcome = _handle_turn(client, state, policy, classifier, save, answers,
                                   _turn_message(items[state.turn_from:state.items_seen]))
        elif first and _undelivered(state, items):
            client.send_message(state.session_id, state.qa[-1]["reply"])
        elif _turn_ended(s, items[state.items_seen:]):
            state.turn_from, state.items_seen = state.items_seen, len(items)
            save(state)
            outcome = _handle_turn(client, state, policy, classifier, save, answers,
                                   _turn_message(items[state.turn_from:state.items_seen]))
        first = False
        if outcome:
            return outcome
        sleep(poll_s)


def _decline_elicitations(client, state: LoopState, session: dict, save) -> None:
    """Decline every pending elicitation: the kit answers only questions asked as text."""
    pending = session.get("pending_elicitations") or []
    for e in pending:
        client.decline_elicitation(state.session_id, e.get("elicitation_id") or e["id"])
        state.tool_questions += 1
    if pending:
        state.declined = True
        save(state)


def _unhandled(state: LoopState, items: list[dict]) -> bool:
    """A turn was saved (items_seen advanced past agent output) but has no qa entry yet."""
    if state.qa and state.qa[-1].get("items_seen") == state.items_seen:
        return False
    return any(_is_output(i) for i in items[state.turn_from:state.items_seen])


def _undelivered(state: LoopState, items: list[dict]) -> bool:
    """The last handled turn's reply was saved but never reached the session (no user item after the turn)."""
    return bool(state.qa) and state.qa[-1].get("items_seen") == state.items_seen \
        and state.qa[-1].get("reply") is not None and not any(_is_user(i) for i in items[state.items_seen:])


def _handle_turn(client, state, policy, classifier, save, answers, message) -> str | None:
    phase = _phase(client, state, policy)
    if policy.kind == "build":
        state.phase = phase
    c = None
    if policy.kind != "review":
        try:
            c = _classify(classifier, message, phase)
        except SimuserFailed as e:
            state.crash_reason = scrub(str(e))[0] or "simulated user failed"
            save(state)
            return "crashed"
    reply = compose_reply(c, phase, answers) if c else None
    if c and phase == "design":
        state.questions += len(c.questions)
        state.asked += [m for m in dict.fromkeys(q.match for q in c.questions if q.match) if m not in state.asked]
    elif c and phase == "build":
        state.late_questions += len(c.questions)

    outcome = None
    declined, state.declined = state.declined, False
    if declined and not (c and c.questions):
        if state.nudges >= MAX_NUDGES:
            outcome, reply = "stalled", None
        else:
            reply = ASK_IN_TEXT
            state.nudges += 1
    elif reply is None:
        if policy.is_finished(client, state, c):
            outcome = "done"
        elif state.nudges >= MAX_NUDGES:
            outcome = "stalled"
        else:
            reply = policy.nudge_text
            state.nudges += 1
    entry, _ = scrub_obj({  # state.json and qa.jsonl must hold no provider secrets the agent printed
        "phase": phase,
        "excerpt": scrub_obj(message)[0][:EXCERPT_CHARS],
        "sha256": hashlib.sha256(message.encode()).hexdigest(),
        "classification": asdict(c) if c else None,
    })
    state.qa.append({**entry, "reply": reply,
                     "items_seen": state.items_seen})  # items_seen marks this turn handled (resume)
    save(state)  # before the send, so a resume reattaches with the counters already advanced
    if reply is not None:
        client.send_message(state.session_id, reply)
    return outcome
