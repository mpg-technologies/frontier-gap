import os
from pathlib import Path

import pytest

from fg.eval.steps import _commit, _export
from fg.eval.workspace import EXCLUDE_DIRS, MAX_FILE_BYTES, REVIEW_EXCLUDE, ROOT_ONLY_FILES, copy_tree, seed


def _put(root: Path, files: dict) -> None:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())


def test_copy_skips_excluded_dirs(tmp_path):
    src = tmp_path / "src"
    _put(src, {"app/main.py": "x = 1", ".venv/lib/a.py": "v", "node_modules/p/i.js": "n",
               "app/__pycache__/m.pyc": "c", ".git/config": "g", ".pytest_cache/f": "p", "docs/design.md": "d"})
    assert copy_tree(src, tmp_path / "out") == []
    got = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file())
    assert got == ["app/main.py", "docs/design.md"]


def test_copy_skips_symlink_out_of_tree(tmp_path):
    src = tmp_path / "src"
    outside = tmp_path / "outside"
    _put(outside, {"secret.txt": "s", "inner/x.txt": "x"})
    _put(src, {"ok.txt": "fine"})
    (src / "link.txt").symlink_to(outside / "secret.txt")
    (src / "dirlink").symlink_to(outside, target_is_directory=True)
    (src / "dangling").symlink_to(tmp_path / "nowhere")
    assert copy_tree(src, tmp_path / "out") == ["dangling: symlink", "dirlink: symlink", "link.txt: symlink"]
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["ok.txt"]


def test_copy_skips_too_large(tmp_path):
    src = tmp_path / "src"
    _put(src, {"big.bin": b"a" * (MAX_FILE_BYTES + 1), "edge.bin": b"a" * MAX_FILE_BYTES, "ok.txt": "fine"})
    assert copy_tree(src, tmp_path / "out") == ["big.bin: too large"]
    assert (tmp_path / "out/edge.bin").exists() and (tmp_path / "out/ok.txt").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read chmod 000 files")
def test_copy_skips_unreadable_file(tmp_path):
    src = tmp_path / "src"
    _put(src, {"locked.txt": "no", "ok.txt": "fine"})
    (src / "locked.txt").chmod(0)
    try:
        assert copy_tree(src, tmp_path / "out") == ["locked.txt: unreadable"]
    finally:
        (src / "locked.txt").chmod(0o644)
    assert (tmp_path / "out/ok.txt").read_text() == "fine"
    assert not (tmp_path / "out/locked.txt").exists()


def test_copy_keeps_non_utf8_bytes(tmp_path):
    src = tmp_path / "src"
    _put(src, {"bin/x.dat": b"\x00\xff\xfe", "empty.txt": b""})
    assert copy_tree(src, tmp_path / "out") == []
    assert (tmp_path / "out/bin/x.dat").read_bytes() == b"\x00\xff\xfe"
    assert (tmp_path / "out/empty.txt").read_bytes() == b""


def test_review_exclude_root_only_files(tmp_path):
    src = tmp_path / "src"
    _put(src, {"report.md": "r", "AGENTS.md": "a", "CLAUDE.md": "c", "docs/report.md": "keep",
               ".claude/settings.json": "{}", "sub/.pi/x": "p", "sub/.claude/y": "y", "sub/app.py": "1"})
    assert ROOT_ONLY_FILES <= REVIEW_EXCLUDE
    assert copy_tree(src, tmp_path / "out", REVIEW_EXCLUDE) == []
    got = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file())
    assert got == ["docs/report.md", "sub/app.py"]


def test_copy_into_existing_dest(tmp_path):
    src = tmp_path / "src"
    _put(src, {"a.txt": "new"})
    _put(tmp_path / "out", {"a.txt": "old", "keep.txt": "k"})
    assert copy_tree(src, tmp_path / "out") == []
    assert (tmp_path / "out/a.txt").read_text() == "new"
    assert (tmp_path / "out/keep.txt").read_text() == "k"


def test_seed_writes_files(tmp_path):
    seed(tmp_path / "work", {"a.txt": "1", "d/e/b.py": "x = 2"})
    assert (tmp_path / "work/a.txt").read_text() == "1"
    assert (tmp_path / "work/d/e/b.py").read_text() == "x = 2"


def test_copy_skips_fifo(tmp_path):
    src = tmp_path / "src"
    _put(src, {"ok.txt": "fine"})
    os.mkfifo(src / "pipe")
    assert copy_tree(src, tmp_path / "out") == ["pipe: not a regular file"]
    assert (tmp_path / "out/ok.txt").read_text() == "fine"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can list chmod 000 dirs")
def test_copy_skips_unlistable_dir(tmp_path):
    src = tmp_path / "src"
    _put(src, {"locked/a.txt": "no", "ok.txt": "fine"})
    (src / "locked").chmod(0)
    try:
        assert copy_tree(src, tmp_path / "out") == ["locked: unreadable"]
    finally:
        (src / "locked").chmod(0o755)
    assert (tmp_path / "out/ok.txt").read_text() == "fine"


def test_copy_keeps_executable_bit(tmp_path):
    src = tmp_path / "src"
    _put(src, {"run.sh": "#!/bin/sh\n", "plain.txt": "p"})
    (src / "run.sh").chmod(0o755)
    (src / "plain.txt").chmod(0o644)
    assert copy_tree(src, tmp_path / "out") == []
    assert os.access(tmp_path / "out/run.sh", os.X_OK)
    assert not os.access(tmp_path / "out/plain.txt", os.X_OK)


def test_commit_and_export_keep_executable_bit(tmp_path):
    ws = tmp_path / "ws"
    _put(ws, {"run.sh": "#!/bin/sh\n", "app/plain.txt": "p"})
    (ws / "run.sh").chmod(0o755)
    _commit(ws, "m", "t")
    _export(ws, "t", tmp_path / "out")
    assert os.access(tmp_path / "out/run.sh", os.X_OK)
    assert not os.access(tmp_path / "out/app/plain.txt", os.X_OK)
