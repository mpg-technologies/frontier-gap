import shutil
from pathlib import Path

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
