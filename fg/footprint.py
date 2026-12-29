"""How much a change request touched, and whether it broke anything that worked before."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from fg.changes import needs_previous
from fg.quality import SKIP_DIRS
from fg.runner import HIDDEN_TESTS, run_hidden_tests

NOT_SOURCE = SKIP_DIRS | {"doc"}
SOURCE_NAMES = {"run.sh"}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def is_source(path: str) -> bool:
    parts = Path(path).parts
    name = parts[-1]
    if any(p in NOT_SOURCE or p.startswith(".") for p in parts[:-1]):
        return False
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return False
    return name.endswith(".py") or name in SOURCE_NAMES  # lock files, data and docs are not design changes


def base_failures(hidden: dict) -> list[str]:
    return [t for t in hidden.get("failed", []) if "base" in hidden.get("failed_tags", {}).get(t, [])]


def footprint(repo: Path, rev_from: str, rev_to: str, crs: list[str], run_tests: bool = True,
              tests_dir: Path = HIDDEN_TESTS) -> dict:
    repo = Path(repo).resolve()
    rows = []
    for line in _git(repo, "diff", "--numstat", rev_from, rev_to).splitlines():
        added, removed, path = line.split("\t", 2)
        binary = added == "-"
        rows.append((0 if binary else int(added), 0 if binary else int(removed), path))
    src = [r for r in rows if is_source(r[2])]
    out = {"files": len(rows), "lines_added": sum(a for a, _, _ in rows), "lines_removed": sum(r for _, r, _ in rows),
           "src_files": len(src), "src_lines": sum(a + r for a, r, _ in src), "changed": [p for _, _, p in rows],
           "hidden": None, "base_failed": []}
    if run_tests:
        with tempfile.TemporaryDirectory(prefix="fg-footprint-") as tmp:
            def snapshot(rev: str, name: str) -> Path:
                """A clone, not a worktree: the scorer may only read the run's repository."""
                path = Path(tmp) / name
                _git(repo, "clone", "--quiet", "--no-checkout", str(repo), str(path))
                _git(path, "checkout", "--quiet", "--detach", rev)
                return path
            hidden = run_hidden_tests(snapshot(rev_to, "app"), crs, tests_dir=tests_dir,
                                      previous=snapshot(rev_from, "previous") if needs_previous(crs) else None)
        out["hidden"] = hidden
        out["base_failed"] = base_failures(hidden)
    return out
