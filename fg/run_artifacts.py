"""Current run artifact names and read compatibility for existing runs."""
from pathlib import Path

SCORECARD = "scorecard.json"
TEST_EVIDENCE = "test-evidence.json"
STAGE_EVIDENCE = "stage-evidence"
ACCEPTANCE_REPLAY = "acceptance-replay"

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
