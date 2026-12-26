import shutil
import sys
from pathlib import Path

import pytest

from fg import mutation as m
from fg.mutation import candidates, mutate_source, mutation

FIX = Path(__file__).parent / "fixtures"


def test_candidates_are_deterministic():
    code = (FIX / "mut_app" / "calc.py").read_text()
    first = candidates({"calc.py": code})
    assert first == candidates({"calc.py": code})
    kinds = {c.kind for c in first}
    assert {"compare", "binop"} <= kinds


def test_mutation_score(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(FIX / "mut_app", app)
    r = mutation(app)
    assert r["total"] == 5 and r["reason"] is None
    assert r["killed"] == 4                       # fee() mutants die, untested() survives
    assert "calc.py:untested" in {s["where"] for s in r["survivors"]}
    assert r["score"] == round(100 * r["killed"] / r["total"], 1)


def test_no_tests(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "calc.py").write_text("def f(a):\n    return a + 1\n")
    r = mutation(app)
    assert r["score"] is None and "no tests" in r["reason"]


def test_failing_own_tests(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(FIX / "mut_app", app)
    (app / "tests" / "test_bad.py").write_text("def test_bad():\n    assert False\n")
    r = mutation(app)
    assert r["score"] is None and "fail before mutation" in r["reason"]
    assert any("test_bad" in line for line in r["failed_tests"])


def test_each_candidate_mutates_its_own_line():
    code = "def f(a, b):\n    if a > b and b < 3:\n        return a + 1\n    return b - a\n"
    original = code.splitlines()
    for c in candidates({"m.py": code}):
        changed = [i + 1 for i, (x, y) in enumerate(zip(original, mutate_source(code, c.index).splitlines())) if x != y]
        assert changed == [c.line], c


def test_mutation_runs_from_a_private_copy(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(FIX / "mut_app", app, ignore=shutil.ignore_patterns(".fg-venv", "__pycache__"))
    before = sorted(p.relative_to(app) for p in app.rglob("*"))
    assert mutation(app)["total"] == 5
    assert sorted(p.relative_to(app) for p in app.rglob("*")) == before  # venv built outside the app dir


def test_mutants_never_reuse_bytecode():
    """Same size and same second as the previous mutant: Python would run the previous mutant's cached bytecode."""
    from fg.mutation import _test_env
    assert _test_env()["PYTHONDONTWRITEBYTECODE"] == "1"


def test_a_crashed_test_process_is_not_a_caught_mutation(tmp_path):
    """Killed for lack of memory, say: nobody's test noticed anything."""
    app = tmp_path / "app"
    shutil.copytree(FIX / "mut_app", app, ignore=shutil.ignore_patterns(".fg-venv", "__pycache__"))
    (app / "conftest.py").write_text(
        "import os\ndef pytest_runtest_logreport(report):\n    if report.failed:\n        os.kill(os.getpid(), 9)\n")
    r = mutation(app)
    assert r["score"] is None and r["killed"] == 0 and "crashed" in r["reason"] and len(r["unmeasured"]) == 4


def _outcomes(monkeypatch, tmp_path, *results):
    """_caught() with these test runs in turn: a list of failures, or an exception. Checks the file is always restored."""
    left, code = list(results), []

    def fake(python, cwd, limit):
        code.append((tmp_path / "a.py").read_bytes())
        r = left.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r
    monkeypatch.setattr(m, "_pytest", fake)
    try:
        return m._caught(None, tmp_path, 1, "a.py", b"mutant", b"original"), code
    finally:
        assert (tmp_path / "a.py").read_bytes() == b"original" and not left


CRASH, SLOW = m.TestsCrashed("x"), m.TestsTimedOut("x")


@pytest.mark.parametrize("runs,caught", [
    ([["FAILED"]], True), ([[]], False),
    ([CRASH, ["FAILED"]], True), ([SLOW, []], False),  # one bad run is tried again
    ([CRASH, CRASH], None), ([CRASH, SLOW], None), ([SLOW, CRASH], None),
    ([SLOW, SLOW, []], True),  # only the mutant hangs
    ([SLOW, SLOW, SLOW], None), ([SLOW, SLOW, CRASH], None), ([SLOW, SLOW, ["FAILED"]], None)])  # the machine is slow
def test_what_a_mutants_test_runs_show(monkeypatch, tmp_path, runs, caught):
    seen, code = _outcomes(monkeypatch, tmp_path, *runs)
    assert seen is caught and code == [b"mutant"] * min(2, len(runs)) + [b"original"] * (len(runs) - 2)


def test_the_original_file_is_restored_after_an_error(monkeypatch, tmp_path):
    with pytest.raises(KeyboardInterrupt):
        _outcomes(monkeypatch, tmp_path, KeyboardInterrupt())


def test_the_limit_follows_the_projects_own_speed():
    assert m.mutant_limit(2, 900, 80, 4) == 45
    assert m.mutant_limit(20, 900, 80, 4) == 200
    assert m.mutant_limit(1, 60, 80, 4) == 30


def test_a_real_run_over_the_limit_is_not_a_failure(tmp_path):
    (tmp_path / "test_a.py").write_text("import time\ndef test(): time.sleep(20)\n")
    with pytest.raises(m.TestsTimedOut):
        m._pytest(Path(sys.executable), tmp_path, 1)


def test_a_few_unmeasured_mutants_are_left_out():
    c = [m.Candidate("a.py", i, "number", i, "a.py:f") for i in range(80)]
    r = m._tally({}, [(x, None if x.index < 4 else x.index % 2 == 0) for x in c])
    assert (r["total"], r["killed"], len(r["unmeasured"]), r["score"]) == (76, 38, 4, 50.0)
    assert m._tally({}, [(x, None if x.index < 5 else True) for x in c])["score"] is None


@pytest.mark.parametrize("encode", [
    lambda text: b"\xef\xbb\xbf" + text.encode(),
    lambda text: ("# coding: latin-1\n# caf\xe9\n" + text).encode("latin-1")], ids=["byte_order_mark", "latin_1"])
def test_every_file_python_can_load_is_mutated(tmp_path, encode):
    app = tmp_path / "app"
    shutil.copytree(FIX / "mut_app", app, ignore=shutil.ignore_patterns(".fg-venv", "__pycache__"))
    (app / "calc.py").write_bytes(encode((app / "calc.py").read_text()))
    (app / "broken.py").write_bytes(b"x = '\xe9'\n")  # Python cannot load this one, so there is nothing to mutate
    r = mutation(app)
    assert (r["killed"], r["total"]) == (4, 5)


def test_a_mutant_that_stops_the_tests_from_loading_is_caught(tmp_path):
    from fg.mutation import _pytest
    import sys
    (tmp_path / "test_a.py").write_text("raise RuntimeError('mutated')\n")
    assert _pytest(Path(sys.executable), tmp_path, 30)
    (tmp_path / "conftest.py").write_text("raise RuntimeError('mutated')\n")
    assert _pytest(Path(sys.executable), tmp_path, 30)


def test_code_too_deep_to_parse_gives_no_mutants():
    good = "def f(x):\n    return x + 1\n"
    assert {c.file for c in candidates({"a.py": good, "b.py": "x = " + "-" * 20000 + "1\n"})} == {"a.py"}
