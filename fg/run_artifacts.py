"""Current run artifact names and read compatibility for existing runs."""
from pathlib import Path

import yaml

SCORECARD = "scorecard.json"
TEST_EVIDENCE = "test-evidence.json"
STAGE_EVIDENCE = "stage-evidence"
ACCEPTANCE_REPLAY = "acceptance-replay"
REPLAY_PENDING = "PENDING"  # in the replay folder while a replay is not complete
PACKAGES = "packages.txt"  # the pinned versions this run was built with; runs from task version 1 have none
TASK_VERSION = 2  # raise it when what the model is asked or given changes: versions are never compared
REVIEW = "review.yaml"  # a person's decisions about one run; see docs/scoring.md

_LEGACY_NAMES = {
    SCORECARD: "card-v2.json",
    TEST_EVIDENCE: "test-evidence-v2.json",
    STAGE_EVIDENCE: "evidence-v2",
    ACCEPTANCE_REPLAY: "acceptance-v2",
}


def saved_artifact(root: Path, name: str, *parts: str) -> Path:
    path = root.joinpath(name, *parts)
    if name in _LEGACY_NAMES and not path.is_file():
        return root.joinpath(_LEGACY_NAMES[name], *parts)
    return path


def raw_meta(run_dir: Path) -> dict:
    path = Path(run_dir) / "meta.yaml"
    return (yaml.safe_load(path.read_text()) if path.is_file() else None) or {}


def task_version(run_dir: Path) -> int:
    """Which version of the task a run was given (runs saved before versions were recorded: 1)."""
    return raw_meta(run_dir).get("task_version", 1)


def package_pins(run_dir: Path) -> Path | None:
    """The run's pinned versions, or None for a run whose model chose its own."""
    path = Path(run_dir) / PACKAGES
    return path if path.is_file() else None
