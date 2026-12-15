from pathlib import Path

from fg.omnigent.workspace import (EXCLUDE_DIRS, MAX_FILE_BYTES, REVIEW_EXCLUDE, download_tree, has_code,
                                   list_files, upload_tree)
from tests.fake_omnigent import FakeOmnigent
from tests.test_omni_client import BUILDER, make


def session(files: dict | None = None):
    fake, c, _ = make()
    sid = c.create_session(c.install_agent(BUILDER), "fg:x:1:build")
    for path, content in (files or {}).items():
        fake.session(sid).write(path, content)
    return fake, c, sid


def test_empty_workspace_lists_nothing():
    _, c, sid = session()
    assert list_files(c, sid) == []
    assert has_code(c, sid) is False


def test_download_excludes_dirs(tmp_path):
    _, c, sid = session({"app/main.py": "x = 1", ".venv/lib/a.py": "v", "node_modules/p/i.js": "n",
                         "app/__pycache__/m.pyc": "c", ".git/config": "g", ".pytest_cache/f": "p",
                         ".fg-venv/b": "b", "docs/design.md": "d"})
    assert sorted(list_files(c, sid)) == ["app/main.py", "docs/design.md"]
    assert set(EXCLUDE_DIRS) >= {".venv", ".fg-venv", "node_modules", "__pycache__", ".git", ".pytest_cache"}
    assert download_tree(c, sid, tmp_path / "ws") == []
    assert (tmp_path / "ws/app/main.py").read_text() == "x = 1"
    assert not (tmp_path / "ws/.venv").exists()


def test_skips_binary_and_large(tmp_path):
    _, c, sid = session({"big.bin": b"a" * 2_100_000, "ok.txt": "fine", "bin/x.dat": b"\x00\xff\xfe"})
    assert MAX_FILE_BYTES == 2_000_000
    skipped = download_tree(c, sid, tmp_path / "ws")
    assert skipped == ["big.bin: too large"]
    assert (tmp_path / "ws/ok.txt").read_text() == "fine"
    assert (tmp_path / "ws/bin/x.dat").read_bytes() == b"\x00\xff\xfe"  # small binary is kept on download
    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "d/a.txt").write_text("hi")
    (src / "d/b.bin").write_bytes(b"\xff\xfe\x00")
    _, c2, sid2 = session()
    assert upload_tree(c2, sid2, src) == ["d/b.bin: not UTF-8"]
    assert list_files(c2, sid2) == ["d/a.txt"]


def test_upload_review_exclusions(tmp_path):
    src = tmp_path / "src"
    for rel in ["AGENTS.md", "CLAUDE.md", ".claude/x", ".pi/y", ".opencode/z", "report.md", "app/main.py",
                "docs/report.md", "sub/AGENTS.md", "x/report.md/inner.txt", ".venv/q", "app/__pycache__/c"]:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("t")
    _, c, sid = session()
    assert upload_tree(c, sid, src, exclude=REVIEW_EXCLUDE) == []
    assert sorted(list_files(c, sid)) == ["app/main.py", "docs/report.md", "sub/AGENTS.md", "x/report.md/inner.txt"]
    _, c2, sid2 = session()
    upload_tree(c2, sid2, src)
    assert "AGENTS.md" in list_files(c2, sid2) and ".venv/q" not in list_files(c2, sid2)


def test_has_code():
    _, c, sid = session({"docs/x.py": "1", "README.md": "r"})
    assert has_code(c, sid) is False
    _, c, sid = session({"docs/x.py": "1", "app/main.py": "2"})
    assert has_code(c, sid) is True


def test_download_rejects_path_escape(tmp_path):
    class Stub:
        def list_dir(self, sid, path=""):
            return [{"path": "../evil", "type": "file", "bytes": 1}, {"path": "/abs", "type": "file", "bytes": 1},
                    {"path": "ok.txt", "type": "file", "bytes": 2}]

        def read_file(self, sid, path):
            return b"hi"

    dest = tmp_path / "ws"
    skipped = download_tree(Stub(), "s", dest)
    assert skipped == ["../evil: unsafe path", "/abs: unsafe path"]
    assert [p.name for p in dest.rglob("*") if p.is_file()] == ["ok.txt"]
    assert not (tmp_path / "evil").exists()


def test_paths_are_encoded(tmp_path):
    _, c, sid = session()
    src = tmp_path / "src"
    (src / "my dir").mkdir(parents=True)
    (src / "my dir/héllo wörld.txt").write_text("ünï")
    assert upload_tree(c, sid, src) == []
    assert list_files(c, sid) == ["my dir/héllo wörld.txt"]
    dest = tmp_path / "ws"
    assert download_tree(c, sid, dest) == []
    assert (dest / "my dir/héllo wörld.txt").read_text() == "ünï"


def test_symlinks_not_followed(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("a")
    (src / "link.txt").symlink_to(outside)
    _, c, sid = session()
    upload_tree(c, sid, src)
    assert list_files(c, sid) == ["a.txt"]
    dest = tmp_path / "ws"
    dest.mkdir()
    (dest / "a.txt").symlink_to(outside)
    _, c2, sid2 = session({"a.txt": "new"})
    assert download_tree(c2, sid2, dest) == ["a.txt: unsafe path"]
    assert outside.read_text() == "secret"
