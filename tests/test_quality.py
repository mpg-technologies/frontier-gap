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


GOOD = "def f():\n    return 1\n"


@pytest.mark.parametrize("files,why", [
    ({"README.md": "x"}, "no Python source files"),
    ({"a.py": GOOD, "b.py": "def g(:\n"}, "does not parse: b.py"),
    ({"a.py": "def g(:\n", "b.py": GOOD, "c.py": "x = \n"}, "does not parse: a.py, c.py"),
    ({"a.py": GOOD, "b.py": b"s = '\xe9'\n"}, "does not parse: b.py"),
    ({"a.py": GOOD, "b.py": "break\n"}, "does not parse: b.py"),
    ({"a.py": GOOD, "b.py": "x = " + "-" * 20000 + "1\n"}, "does not parse: b.py"),
    ({"a.py": GOOD, "b.py": "x = a" + ".b" * 20000 + "\n"}, "does not parse: b.py"),
    ({"a.py": "x = 1\n"}, "no functions"),
    ({"a.py": GOOD}, None),
    ({"a.py": b"\xef\xbb\xbf" + GOOD.encode()}, None),
    ({"a.py": GOOD, "b.py": b"# coding: latin-1\ns = '\xe9'\n"}, None)],
    ids=["no source", "one broken", "two broken", "not utf-8", "break outside loop", "too deep to parse", "too deep to build", "no functions", "good", "byte order mark", "latin-1"])
def test_unusable_code_is_named(tmp_path, monkeypatch, files, why):
    """What Python itself accepts is usable, whatever its encoding; what it refuses is not."""
    monkeypatch.setattr("fg.quality._run", lambda *args, **kw: "")
    for name, text in files.items():
        (tmp_path / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    assert quality(tmp_path)["unusable"] == why


BRANCHES = "".join(f"    if x == {i}:\n        x += {i}\n" for i in range(12))
FAULTY = f"import os\n\n\ndef f(x: int) -> int:\n{BRANCHES}    return x\n\n\ny: int = 'é'\n"


def _measured(folder, files):
    folder.mkdir()
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return quality(folder)


@pytest.mark.parametrize("encoded,plain", [
    (b"\xef\xbb\xbf" + FAULTY.encode(), FAULTY),
    (b"# coding: latin-1\n" + FAULTY.encode("latin-1"), "# a comment 1234\n" + FAULTY),
    (b"#!/usr/bin/env python\n# -*- coding: cp1252 -*-\n" + FAULTY.encode("cp1252"),
     "#!/usr/bin/env python\n# a comment\n" + FAULTY)], ids=["byte order mark", "latin-1", "cp1252 on line 2"])
def test_encoding_does_not_change_the_measurement(tmp_path, encoded, plain):
    expected = _measured(tmp_path / "plain", {"a.py": plain.encode()})
    assert not expected["reasons"] and expected["cc_max"] == 13 and expected["mypy_errors"] == 1
    assert expected["ruff_issues"] and expected["dead_code"]
    assert _measured(tmp_path / "encoded", {"a.py": encoded}) == expected
    assert (tmp_path / "encoded" / "a.py").read_bytes() == encoded  # the project itself is not rewritten


@pytest.mark.parametrize("settings", [
    {"pyproject.toml": '[tool.mypy]\nplugins = ["pydantic.mypy"]\n'},
    {"pyproject.toml": "[broken\n"},
    {"mypy.ini": "[mypy]\nignore_errors = True\n"},
    {"radon.cfg": "[radon]\ncc_min = F\n"},
    {"setup.cfg": "[radon]\ncc_min = F\n[mypy]\nignore_errors = True\n"},
    {"pyproject.toml": '[tool.radon]\ncc_min = "F"\n[tool.vulture]\nignore_names = ["os"]\n'}],
    ids=["missing plugin", "invalid toml", "mypy.ini", "radon.cfg", "setup.cfg", "pyproject"])
def test_a_project_cannot_change_how_it_is_measured(tmp_path, settings):
    expected = _measured(tmp_path / "plain", {"a.py": FAULTY.encode()})
    files = {"a.py": FAULTY.encode(), **{name: text.encode() for name, text in settings.items()}}
    assert _measured(tmp_path / "project", files) == expected


def test_a_file_radon_refuses_is_a_failed_tool(tmp_path, monkeypatch):
    refused = '{"a.py": {"error": "invalid non-printable character U+FEFF (<unknown>, line 1)"}}'
    monkeypatch.setattr("fg.quality._run", lambda uvx, tool, *args: refused if tool[0].startswith("radon") else "")
    q = _measured(tmp_path / "app", {"a.py": GOOD.encode()})
    assert q["cc_max"] is None and "a.py" in q["reasons"]["cc_max"] and "U+FEFF" in q["reasons"]["cc_max"]
    assert q["unusable"] is None


def test_a_folder_named_like_a_source_file_is_not_one(tmp_path):
    (tmp_path / "d.py").mkdir()
    (tmp_path / "a.py").write_text(GOOD)
    assert [p.name for p in source_files(tmp_path)] == ["a.py"]
