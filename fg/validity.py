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


def _meta(run_dir: Path) -> dict:
    path = Path(run_dir) / "meta.yaml"
    return (yaml.safe_load(path.read_text()) if path.is_file() else None) or {}


def unconfirmed_sessions(run_dir: Path) -> list[str] | None:
    """Sessions whose provider lookup got no answer, or None when the run recorded no lookups. A missing
    answer says nothing about who served the model, so this is reported, not held against the run."""
    served = _meta(run_dir).get("served_by")
    return sorted(name for name, by in served.items() if by == "unconfirmed") if served else None


def invalid_reason(run_dir: Path) -> str | None:
    """Why this run must not be scored, or None."""
    meta = _meta(run_dir)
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
