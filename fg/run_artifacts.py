"""Current run artifact names and read compatibility for existing runs."""
import json
import sys
from pathlib import Path

import yaml

from fg.changes import SET

SCORECARD = "scorecard.json"
TEST_EVIDENCE = "test-evidence.json"
STAGE_EVIDENCE = "stage-evidence"
ACCEPTANCE_REPLAY = "acceptance-replay"
REPLAY_PENDING = "PENDING"  # in the replay folder while a replay is not complete
PACKAGES = "packages.txt"  # the pinned versions this run was built with; runs from task version 1 have none
# It belongs to the tests in use (fg.changes). Raise it when what the model is asked or given changes: versions are never
# compared.
TASK_VERSION = SET["task_version"]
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
    """Which version of the task a run was given (runs saved before versions were recorded: 1). A run whose records are
    lost counts as one that these tests score: it must show up as incomplete, not be left out."""
    meta = raw_meta(run_dir)
    return meta.get("task_version", 1 if meta.get("combo") else SET["scores"][0])


class OtherTask(ValueError):
    pass


def _scored() -> str:
    return f"the tests in use score task version {' and '.join(map(str, SET['scores']))}"


def require_scored(run_dir: Path) -> None:
    """Refuse a run of another task: its changes, tests and points are not those in use."""
    if task_version(run_dir) not in SET["scores"]:
        raise OtherTask(f"{run_dir} was made with task version {task_version(run_dir)}, but {_scored()}. Install the tests it "
                        "was made with (docs/runbook.md)")


def scored_runs(runs: list[Path]) -> list[Path]:
    """The runs these tests can score. The others are named, so that nothing goes missing silently."""
    other = [d for d in runs if task_version(d) not in SET["scores"]]
    if other:
        names = [f"{d.parent.name}/{d.name} (version {task_version(d)})" for d in other]
        print(f"left out {len(names)} runs of another task, because {_scored()}: {', '.join(names)}", file=sys.stderr)
    return [d for d in runs if d not in other]


def _unstarted(run_dir: Path) -> bool:
    """Whether the records prove that no model was given anything: at most the design step was entered, without a session."""
    path = run_dir / "state.json"
    state = json.loads(path.read_text()) if path.is_file() else {}
    steps = state.get("steps") or {}
    return (not state.get("done") and set(steps) <= {"design"} and steps.get("design") in (None, {"status": "running"})
            and not any((run_dir / d).exists() for d in ("workspace", "work", "sessions")))


def require_current(run_dir: Path) -> None:
    """Refuse to go on with a run that was started on another task. Scoring may accept older versions; a paid session may not."""
    meta = raw_meta(run_dir)
    given = meta.get("task_version", 1 if meta.get("combo") else None)
    if given is None and _unstarted(Path(run_dir)):
        return
    if given != TASK_VERSION:
        raise OtherTask(f"{Path(run_dir).parent.name}/{Path(run_dir).name} was started on "
                        f"{'an unknown task version' if given is None else f'task version {given}'}, and the tests in use are for "
                        f"version {TASK_VERSION}: it cannot go on with them")


def package_pins(run_dir: Path) -> Path | None:
    """The run's pinned versions, or None for a run whose model chose its own."""
    path = Path(run_dir) / PACKAGES
    return path if path.is_file() else None
