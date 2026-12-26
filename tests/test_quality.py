from pathlib import Path

import pytest

from fg.abstractions import single_use_abstractions
from fg.quality import quality, source_files

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def clean():
    return quality(FIX / "clean_app")


@pytest.fixture(scope="module")
def messy():
    return quality(FIX / "messy_app")


def test_source_files_skip_tests_and_venv(tmp_path):
    for rel in ("pkg/a.py", "tests/test_a.py", "pkg/test_b.py", "conftest.py", ".fg-venv/lib/x.py", "pkg/b_test.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n")
    assert [p.relative_to(tmp_path).as_posix() for p in source_files(tmp_path)] == ["pkg/a.py"]


def test_messy_has_more_duplication(clean, messy):
    assert messy["dup_lines"] > 0 and clean["dup_lines"] == 0
    assert messy["dup_pct"] > clean["dup_pct"]


def test_messy_has_higher_complexity(clean, messy):
    assert messy["cc_max"] > 10 >= clean["cc_max"]
    assert messy["funcs_over_10"] >= 1 and clean["funcs_over_10"] == 0


def test_messy_mixes_web_and_db(clean, messy):
    assert messy["mixed_modules"] == 1 and clean["mixed_modules"] == 0
    assert clean["imports"]["svc/web.py"] == ["web"] and clean["imports"]["svc/store.py"] == ["db"]


def test_single_use_abstraction_found(clean, messy):
    assert messy["single_use_abstractions"] == 1 and clean["single_use_abstractions"] == 0


def test_function_length_and_loc(clean, messy):
    assert messy["fn_len_max"] > clean["fn_len_max"]
    assert clean["loc"] > 0 and messy["loc"] > clean["loc"]


def test_lint_type_and_dead_code_are_counted(clean):
    for key in ("ruff_issues", "mypy_errors", "dead_code"):
        assert isinstance(clean[key], int), (key, clean["reasons"].get(key))


def test_missing_tool(tmp_path):
    q = quality(FIX / "clean_app", uvx=None)
    assert q["cc_max"] is None and "uvx" in q["reasons"]["cc_max"]
    assert q["fn_len_max"] is not None  # own AST metrics still work
    assert q["single_use_abstractions"] == 0


def test_protocol_with_two_structural_implementations_is_fine():
    code = {
        "a.py": "from typing import Protocol\nclass Store(Protocol):\n    def get(self): ...\n    def put(self): ...\n",
        "b.py": "class Mem:\n    def get(self): ...\n    def put(self): ...\nclass Sql:\n    def get(self): ...\n    def put(self): ...\n",
    }
    assert single_use_abstractions(code) == 0
    code["b.py"] = "class Mem:\n    def get(self): ...\n    def put(self): ...\n"
    assert single_use_abstractions(code) == 1


def test_code_that_does_not_parse_gets_the_worst_type_score_not_none(tmp_path, monkeypatch):
    """Left unmeasured, a run that ends with a syntax error would drop out of the comparison."""
    from fg import quality as q
    (tmp_path / "bad.py").write_text("def f(:\n    pass\n")

    def broken(uvx, tool, cwd, ok_codes=(0,)):
        if tool[0].startswith("mypy"):
            raise RuntimeError("mypy exited 2: bad.py:1: error: invalid syntax  [syntax]")
        return "[]" if tool[0].startswith("ruff") else ""
    monkeypatch.setattr(q, "_run", broken)
    r = q.quality(tmp_path, uvx="uvx")
    assert r["mypy_errors"] == r["loc"] == 2 and "mypy_errors" not in r["reasons"]

    def unreachable(uvx, tool, cwd, ok_codes=(0,)):
        raise RuntimeError("mypy exited 2: Failed to fetch https://pypi.org/simple/mypy/")
    monkeypatch.setattr(q, "_run", unreachable)
    assert q.quality(tmp_path, uvx="uvx")["mypy_errors"] is None  # the tool failed, whatever the code is like
