"""Move a workspace in and out of an Omnigent sandbox."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from fg.omnigent.client import OmnigentError

EXCLUDE_DIRS = frozenset({".venv", ".fg-venv", "node_modules", "__pycache__", ".git", ".pytest_cache"})
REVIEW_EXCLUDE = frozenset({"AGENTS.md", "CLAUDE.md", ".claude", ".pi", ".opencode", "report.md"})
ROOT_ONLY_FILES = frozenset({"AGENTS.md", "CLAUDE.md", "report.md"})  # in REVIEW_EXCLUDE; dropped only at the root
MAX_FILE_BYTES = 2_000_000


def _unsafe(path: str) -> bool:
    p = PurePosixPath(path)
    return not path or p.is_absolute() or ".." in p.parts or "." in p.parts


def _walk(client, session_id: str) -> tuple[list[dict], list[str]]:
    """Recursive file entries (exclusions applied) plus paths rejected as unsafe."""
    files: list[dict] = []
    unsafe: list[str] = []
    stack = [""]
    while stack:
        for e in client.list_dir(session_id, stack.pop()):
            path = e["path"]
            if _unsafe(path):
                unsafe.append(path)
            elif EXCLUDE_DIRS & set(PurePosixPath(path).parts):
                continue
            elif e["type"] == "directory":  # the live server's name (checked 2026-12-14)
                stack.append(path)
            else:
                files.append(e)
    return sorted(files, key=lambda e: e["path"]), unsafe


def list_files(client, session_id: str) -> list[str]:
    return [e["path"] for e in _walk(client, session_id)[0]]


def download_tree(client, session_id: str, dest: Path) -> list[str]:
    """Copy the session's workspace into ``dest``; returns what was skipped and why. A file that cannot be read
    (gone since the listing, or an error status) is skipped as "<path>: <status>", never fatal. Whether the session
    itself still exists is the caller's question, asked before calling."""
    files, unsafe = _walk(client, session_id)
    skipped = [f"{p}: unsafe path" for p in unsafe]
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    for e in files:
        rel = e["path"]
        if (e.get("bytes") or 0) > MAX_FILE_BYTES:
            skipped.append(f"{rel}: too large")
            continue
        target = dest / rel
        if not (root in target.resolve().parents) or any(
                (dest.joinpath(*PurePosixPath(rel).parts[:i])).is_symlink()
                for i in range(1, len(PurePosixPath(rel).parts) + 1)):
            skipped.append(f"{rel}: unsafe path")
            continue
        try:
            data = client.read_file(session_id, rel)
        except OmnigentError as e:
            skipped.append(f"{rel}: {e.status}")
            continue
        if len(data) > MAX_FILE_BYTES:
            skipped.append(f"{rel}: too large")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return sorted(skipped)


def upload_tree(client, session_id: str, src: Path, exclude: frozenset[str] = frozenset()) -> list[str]:
    src = Path(src)
    skipped: list[str] = []
    generic = exclude - ROOT_ONLY_FILES
    dir_names = EXCLUDE_DIRS | generic  # excluded as any path segment
    root_files = exclude & ROOT_ONLY_FILES  # excluded only when at the workspace root
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        rel_dir = Path(dirpath).relative_to(src)
        dirnames[:] = sorted(d for d in dirnames if d not in dir_names
                             and (rel_dir / d).as_posix() not in generic and not (Path(dirpath) / d).is_symlink())
        for name in sorted(filenames):
            rel = (rel_dir / name).as_posix()
            f = Path(dirpath) / name
            if name in dir_names or rel in generic or rel in root_files or f.is_symlink():
                continue
            try:
                text = f.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                skipped.append(f"{rel}: not UTF-8")
                continue
            client.write_file(session_id, rel, text)
    return skipped


def has_code(client, session_id: str) -> bool:
    return any(p.endswith(".py") and not p.startswith("docs/") for p in list_files(client, session_id))
