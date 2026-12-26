"""Frontier Gap eval kit tooling."""
from pathlib import Path

__version__ = "0.3.0"  # also in pyproject.toml, uv.lock and CHANGELOG.md; see docs/releasing.md
ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "kit"
# The evaluator's fixtures live here. Agent containers receive separate workspaces.
PRIVATE = KIT / "private"
PRIVATE_MISSING = ("kit/private is missing or empty: it holds the hidden tests and answers. "
                   "Restore kit/private from a complete Frontier Gap checkout.")


def has_private() -> bool:
    return (PRIVATE / "hidden_tests").is_dir()
