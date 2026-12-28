"""Shared types for the harness layer."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from fg.eval.config import Role


@dataclass
class ContainerSpec:
    name: str
    image: str
    mounts: dict[Path, str]  # host path -> container path
    env: dict[str, str]
    networks: list[str]
    aliases: list[str] = field(default_factory=list)


@dataclass
class Session:
    """One harness session: its own container, home folder (harness config and session files) and work folder.
    ``judge`` sessions (simulated user, reviewer) join the run's judge network without the build proxy env."""
    name: str
    role: Role
    home: Path  # mounted at /home/agent
    work: Path  # mounted at /work
    container: str
    run_id: str
    harness_session_id: str | None = None
    judge: bool = False
    packages: Path | None = None  # pinned Python package versions pip must keep to


@dataclass
class RoundBudget:
    deadline: float | None  # absolute time, on the Harness's clock
    max_cost_usd: float | None
    prior_cost_usd: float = 0.0  # the session's cost before this round


ROUND_STATUSES = ("ok", "error", "timeout", "over_budget")


@dataclass
class RoundResult:
    items: list[dict]
    final_text: str
    session_cost_usd: float
    status: str  # one of ROUND_STATUSES
    harness_session_id: str | None
    error: str | None = None
    stop: str | None = None  # how the last reply ended: length | context | unclear | end, None if the harness does not say
    cut_replies: int = 0  # replies cut off at the reply limit, the harness's own recoveries included


# -- normalised items (the transcript's shape) -------------------------------------------------------------------

def message_item(role: str, text: str) -> dict:
    return {"type": "message", "data": {"role": role, "content": [{"type": "output_text", "text": text}]}}


def call_item(name: str, arguments: str, call_id: str) -> dict:
    return {"type": "function_call", "data": {"name": name, "arguments": arguments, "call_id": call_id}}


def output_item(call_id: str, output: str) -> dict:
    return {"type": "function_call_output", "data": {"call_id": call_id, "output": output}}


def error_item(message: str) -> dict:
    return {"type": "error", "data": {"message": message}}
