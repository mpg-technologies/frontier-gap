"""Frontier Gap eval kit tooling."""
import os
from pathlib import Path

__version__ = "0.6.0"  # also in pyproject.toml, uv.lock and CHANGELOG.md; see docs/releasing.md
ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "kit"


def _tests_kit() -> Path:
    """The folder with the hidden tests and answers in use. kit/private comes with the repo. Tests that are not public go in
    kit/local, which git ignores, and take its place. FG_PRIVATE_KIT names another folder and goes before both."""
    named, local = os.environ.get("FG_PRIVATE_KIT"), KIT / "local"
    return Path(named).resolve() if named else local.resolve() if (local / "hidden_tests").is_dir() else KIT / "private"


# Agent containers receive separate workspaces and never see this folder.
PRIVATE = _tests_kit()
PRIVATE_MISSING = (f"{PRIVATE.relative_to(ROOT) if PRIVATE.is_relative_to(ROOT) else PRIVATE} is missing or empty: it holds the hidden "
                   "tests and answers. Restore kit/private from a complete Frontier Gap checkout, or put tests you were "
                   "given in kit/local.")


def kit_file(name: str) -> Path:
    """A task or scoring file. Tests may bring their own at the same place, e.g. scoring/points.yaml."""
    own = PRIVATE / name
    return own if own.is_file() else KIT / name


def has_private() -> bool:
    return (PRIVATE / "hidden_tests").is_dir()
