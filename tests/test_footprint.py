import shutil
import subprocess
from pathlib import Path

from fg.footprint import footprint

FIX = Path(__file__).parent / "fixtures"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def make_repo(tmp_path, src: Path):
    repo = tmp_path / "repo"
    shutil.copytree(src, repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    return repo


def commit(repo, msg):
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD").strip()


def test_counts_match_numstat(tmp_path):
    repo = make_repo(tmp_path, FIX / "tiny_app")
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "app.py").write_text((repo / "app.py").read_text() + "\n\ndef extra():\n    return 1\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("def test_x():\n    pass\n")
    (repo / "docs").mkdir()
    (repo / "docs" / "design.md").write_text("# notes\n")
    second = commit(repo, "two")
    numstat = [line.split("\t") for line in git(repo, "diff", "--numstat", first, second).splitlines()]
    f = footprint(repo, first, second, [], run_tests=False)
    assert f["files"] == len(numstat) == 3
    assert f["lines_added"] == sum(int(a) for a, _, _ in numstat)
    assert f["lines_removed"] == sum(int(r) for _, r, _ in numstat)
    assert f["src_files"] == 1 and f["src_lines"] == 4
    assert f["hidden"] is None and f["base_failed"] == []


def test_regressions_from_hidden_tests_at_rev_to(tmp_path):
    repo = make_repo(tmp_path, FIX / "tiny_app")
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "app.py").write_text((repo / "app.py").read_text().replace('{"pong": True}', '{"pong": False}'))
    second = commit(repo, "break ping")
    f = footprint(repo, first, second, [], tests_dir=FIX / "tiny_tests")
    assert f["hidden"]["ok"] and f["hidden"]["total"] == 2
    assert f["base_failed"] == ["test_tiny.py::test_ping", "test_tiny.py::test_ping_again"]  # "extra" counts as base
    assert (repo / "app.py").read_text().count("False") == 1   # the repo itself is untouched


def test_only_code_counts_as_source(tmp_path):
    repo = make_repo(tmp_path, FIX / "tiny_app")
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "uv.lock").write_text("x\n" * 500)
    (repo / "data.db").write_text("x\n")
    (repo / "run.sh").write_text((repo / "run.sh").read_text() + "# tweak\n")
    second = commit(repo, "lock")
    f = footprint(repo, first, second, [], run_tests=False)
    assert f["src_files"] == 1 and f["src_lines"] == 1
