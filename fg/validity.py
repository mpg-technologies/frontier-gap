"""Whether a run is a fair attempt: a crash or a wrong provider says nothing about the model."""
from pathlib import Path

import yaml

from fg.run_artifacts import REVIEW

DECISIONS = {"invalid", "accept_crash", "own_tests_fail"}


def read_review(run_dir: Path) -> dict:
    """The person's decisions in review.yaml ({} without one). Each needs a written reason."""
    path = Path(run_dir) / REVIEW
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict) or set(data) - DECISIONS:
        raise ValueError(f"{REVIEW} may only contain {', '.join(sorted(DECISIONS))}")
    crashes = data.get("accept_crash", {})
    reasons = [data[k] for k in ("invalid", "own_tests_fail") if k in data]
    if not isinstance(crashes, dict) or not all(isinstance(r, str) and r.strip() for r in [*reasons, *crashes.values()]):
        raise ValueError(f"every decision in {REVIEW} needs a reason")
    return data


def rejected(run_dir: Path) -> bool:
    """A person ruled the run out: never resume it, whatever state it stopped in."""
    return "invalid" in read_review(run_dir)


def crashed_steps(meta: dict) -> dict[str, str]:
    """Model steps that crashed, with the recorded reason."""
    steps = {"design": meta.get("design"), "build": meta, **(meta.get("maintainer") or {})}
    return {name: str(m.get("crash_reason") or "no reason recorded") for name, m in steps.items()
            if isinstance(m, dict) and m.get("outcome") == "crashed"}


def invalid_reason(run_dir: Path) -> str | None:
    """Why this run must not be scored, or None."""
    path = Path(run_dir) / "meta.yaml"
    meta = (yaml.safe_load(path.read_text()) if path.is_file() else None) or {}
    review = read_review(run_dir)
    if "invalid" in review:
        return review["invalid"]
    accepted = review.get("accept_crash", {})
    crashes = [f"{step} crashed: {why}" for step, why in crashed_steps(meta).items() if step not in accepted]
    if crashes:
        return "; ".join(crashes)
    if meta.get("served_mismatch"):
        return f"served by the wrong provider: {meta['served_mismatch']}"
    return None
