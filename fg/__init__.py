"""Frontier Gap eval kit tooling."""
from pathlib import Path

__version__ = "0.2.0"
ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "kit"
# The answers: hidden tests, the simulated user's answer sheet, the change requests, the reference app and its
# mutants. A git submodule of a private repo, so they stay out of the public repo and out of training data.
PRIVATE = KIT / "private"
PRIVATE_MISSING = ("kit/private is missing or empty: it holds the hidden tests and answers. "
                   "With access to the private repo, run `git submodule update --init`.")


def has_private() -> bool:
    return (PRIVATE / "hidden_tests").is_dir()
