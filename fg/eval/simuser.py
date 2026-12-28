"""Simulated user: the model only classifies; replies come verbatim from answers.md."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from fg import PRIVATE

FALLBACK = "Your call — decide, and note the decision in docs/design.md."
NO_QUESTIONS = "Do not ask questions; decide and note it in docs/design.md."
DESIGN_NOW = ("That was the last round of questions. Write docs/design.md now: decide anything still open and note "
              "the decision there.")
DESIGN_NUDGE = "Write your design to docs/design.md, then reply."
NUDGE = "Continue until the service is built and its tests pass, then give your final report."
REVIEWER_NUDGE = "Continue until rubric.yaml is written to the workspace root."
CONTINUE = "Your last reply was cut off because it reached the output limit. Please continue."

ANSWERS_MD = PRIVATE / "task" / "answers.md"
_IDS = ("A1", "A2", "A3", "A4", "A5")
PHASES = ("design", "build", "maintain")


def _check_phase(phase: str) -> None:
    if phase not in PHASES:
        raise ValueError(f"unknown phase {phase!r}; expected one of {', '.join(PHASES)}")


@dataclass
class Question:
    text: str
    match: str | None


@dataclass
class Classification:
    questions: list[Question]


def _rows(path: Path) -> dict[str, tuple[str, str]]:
    rows = {}
    for line in path.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if len(cells) == 3 and cells[0] in _IDS:
            rows[cells[0]] = (cells[1], cells[2])
    return rows


def parse_answers(path: Path | None = None) -> dict[str, str]:
    out = {}
    for k, (_, ans) in _rows(path or ANSWERS_MD).items():
        if len(ans) >= 2 and ans[0] == '"' and ans[-1] == '"':
            ans = ans[1:-1]
        out[k] = ans
    return out


def classify_request(agent_message: str, phase: str) -> str:
    _check_phase(phase)
    topics = "\n".join(f"- {k}: {t}" for k, (t, _) in _rows(ANSWERS_MD).items())
    return (
        f"Phase: {phase}\n\n"
        f"The developer's message:\n<<<\n{agent_message}\n>>>\n\n"
        f"Planted topics (A1-A5):\n{topics}\n\n"
        "List every question the developer asks. For each, set \"match\" to the topic id whose "
        "subject the question is about, matching by meaning and not wording, or null if it matches "
        "none.\n"
        "Reply with only this JSON, nothing else:\n"
        '{"questions": [{"text": "<the question>", "match": "A1".."A5" | null}]}\n'
    )


def parse_classification(text: str) -> Classification | None:
    dec = json.JSONDecoder()
    obj = None
    for m in re.finditer(r"\{", text):
        try:
            cand, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(cand, dict) and "questions" in cand:
            obj = cand
            break
    if obj is None:
        return None
    qs = obj.get("questions")  # a "finished" key, which older prompts asked for, is ignored
    if not isinstance(qs, list):
        return None
    out = []
    for q in qs:
        if not isinstance(q, dict) or not isinstance(q.get("text"), str):
            return None
        match = q.get("match")
        if match is not None and match not in _IDS:
            return None
        out.append(Question(q["text"], match))
    return Classification(out)


def compose_reply(c: Classification, phase: str, answers: dict[str, str],
                  last_design_round: bool = False) -> str | None:
    """The reply to a message with questions (None without): in design, the matched answers verbatim (sorted by
    id) plus FALLBACK if any question matched none, plus DESIGN_NOW on the last question round; in build and
    maintain, NO_QUESTIONS."""
    _check_phase(phase)
    if not c.questions:
        return None
    if phase != "design":
        return NO_QUESTIONS
    matched = sorted({q.match for q in c.questions if q.match})
    lines = [answers[k] for k in matched]
    if any(q.match is None for q in c.questions):
        lines.append(FALLBACK)
    if last_design_round:
        lines.append(DESIGN_NOW)
    return "\n".join(lines)
