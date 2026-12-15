import pytest

from fg.validate import MutantError, apply_mutant


def _ref(tmp_path, text):
    ref = tmp_path / "ref"
    (ref / "pkg").mkdir(parents=True)
    (ref / "pkg" / "m.py").write_text(text)
    return ref


def test_apply_mutant_replaces_once(tmp_path):
    ref = _ref(tmp_path, "a = 1\nb = 2\n")
    out = apply_mutant(ref, {"name": "m", "file": "pkg/m.py", "old": "b = 2", "new": "b = 3"}, tmp_path / "work")
    assert (out / "pkg" / "m.py").read_text() == "a = 1\nb = 3\n"
    assert (ref / "pkg" / "m.py").read_text() == "a = 1\nb = 2\n"


def test_apply_mutant_old_text_missing(tmp_path):
    ref = _ref(tmp_path, "a = 1\n")
    with pytest.raises(MutantError, match="found 0 times"):
        apply_mutant(ref, {"name": "m", "file": "pkg/m.py", "old": "zzz", "new": "y"}, tmp_path / "work")


def test_apply_mutant_old_text_twice(tmp_path):
    ref = _ref(tmp_path, "x\nx\n")
    with pytest.raises(MutantError, match="found 2 times"):
        apply_mutant(ref, {"name": "m", "file": "pkg/m.py", "old": "x", "new": "y"}, tmp_path / "work")
