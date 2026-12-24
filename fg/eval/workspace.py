"""Copy work folders back to the host tree the kit commits, and seed new ones."""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

EXCLUDE_DIRS = frozenset({".venv", ".fg-venv", "node_modules", "__pycache__", ".git", ".pytest_cache"})
REVIEW_EXCLUDE = frozenset({"AGENTS.md", "CLAUDE.md", ".claude", ".pi", ".opencode", "report.md"})
ROOT_ONLY_FILES = frozenset({"AGENTS.md", "CLAUDE.md", "report.md"})  # in REVIEW_EXCLUDE; dropped only at the root
MAX_FILE_BYTES = 2_000_000


def copy_tree(src: Path, dest: Path, exclude: frozenset[str] = frozenset()) -> list[str]:
    """Copy ``src`` into ``dest`` (which may already exist) byte for byte, executable bits included; returns the sorted "<rel>: <reason>"
    skips. Symlinks (file or directory, never followed) are skipped as "symlink", files over MAX_FILE_BYTES as
    "too large", unreadable files as "unreadable". EXCLUDE_DIRS and the generic ``exclude`` names are dropped
    silently as any path segment; names in ROOT_ONLY_FILES only at the root. One bad file never fails the copy."""
    src, dest = Path(src), Path(dest)
    skipped: list[str] = []
    names = EXCLUDE_DIRS | (exclude - ROOT_ONLY_FILES)
    root_files = exclude & ROOT_ONLY_FILES
    dest.mkdir(parents=True, exist_ok=True)
    def unlistable(err: OSError) -> None:
        skipped.append(f"{Path(err.filename).relative_to(src).as_posix()}: unreadable")

    for dirpath, dirnames, filenames in os.walk(src, followlinks=False, onerror=unlistable):
        here = Path(dirpath)
        rel_dir = here.relative_to(src)
        keep = []
        for d in sorted(dirnames):
            if d in names:
                continue
            if (here / d).is_symlink():
                skipped.append(f"{(rel_dir / d).as_posix()}: symlink")
            else:
                keep.append(d)
        dirnames[:] = keep
        (dest / rel_dir).mkdir(parents=True, exist_ok=True)
        for name in sorted(filenames):
            rel = (rel_dir / name).as_posix()
            f = here / name
            if name in names or rel in root_files:
                continue
            if f.is_symlink():
                skipped.append(f"{rel}: symlink")
                continue
            try:
                st = f.stat()
                if not stat.S_ISREG(st.st_mode):  # FIFO, socket, device: opening could block forever
                    skipped.append(f"{rel}: not a regular file")
                    continue
                if st.st_size > MAX_FILE_BYTES:
                    skipped.append(f"{rel}: too large")
                    continue
                target = dest / rel_dir / name
                with f.open("rb") as r, target.open("wb") as w:
                    shutil.copyfileobj(r, w)
                if st.st_mode & 0o111:  # keep "executable", the one mode bit git records
                    target.chmod(target.stat().st_mode | 0o111)
            except OSError:
                try:
                    (dest / rel_dir / name).unlink(missing_ok=True)
                except OSError:
                    pass
                skipped.append(f"{rel}: unreadable")
    return sorted(skipped)


def seed(work: Path, files: dict[str, str]) -> None:
    """Write ``files`` (relative path -> text) under ``work``, creating folders as needed."""
    work = Path(work)
    for rel, text in files.items():
        target = work / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
