"""What a tested model runs under besides the task: its harness, provider and reply limit, and what happens after a reply
is cut off. Sessions under different setups are never continued as one run, finished as one batch or compared."""
from __future__ import annotations

import re

from fg.eval.config import Price, Role, reply_limit
from fg.eval.simuser import CONTINUE
from fg.eval.turnloop import MAX_NUDGES
from fg.harness import images

PACKAGES = {"claude-code": "claude-code", "pi": "pi-coding-agent", "codex": "codex"}  # as the agent image installs them


def harness_version(harness: str) -> str:
    text = (images.IMAGES["agent"] / "Containerfile").read_text()
    return re.search(rf"/{PACKAGES[harness]}@([0-9.]+)", text)[1]


def setup(role: Role, prices: dict[str, Price]) -> dict:
    """The setup of a combination's sessions. Where its parts must match between combinations: see fg.compare."""
    return {"harness": f"{role.harness} {harness_version(role.harness)}", "model": role.model, "backend": role.backend,
            "provider": role.provider, "reasoning_effort": role.reasoning_effort,
            "reply_limit": reply_limit(role, prices),
            "continue": {"message": CONTINUE, "most": MAX_NUDGES}}


def differs(a: dict | None, b: dict | None) -> str:
    """The parts in which two setups differ, or all of it when one was never recorded."""
    if not a or not b:
        return "setup not recorded"
    return ", ".join(k for k in {**a, **b} if a.get(k) != b.get(k))
