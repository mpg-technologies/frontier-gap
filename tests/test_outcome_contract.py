"""What docs/superpowers/specs/2026-12-26-trustworthy-scoring-design.md says about a run's outcome and about comparing
runs, as tests. Each outcome case breaks a good run in one way. The spec's other findings are tested beside their code.
A rule the kit does not keep yet is marked with its finding; the fix deletes the mark."""
import json
import os
import subprocess
import sys

import pytest

from fg import ROOT, quality
from fg.compare import comparison
from fg.evidence import summarize
from fg.runner import HIDDEN_TESTS, _summarise
from fg.score import CRS, score as score_v1
from fg.scoring import score
from test_evidence import stages
from test_scoring import DEAD, _break, _evidence, run  # noqa: F401

VALID = "def total(prices):\n    return sum(prices)\n"
UNPARSABLE = "def total(:\n    pass\n"


def broken_today(finding: str):
    """Strict: once the finding is fixed, a mark left behind fails the suite."""
    return pytest.mark.xfail(strict=True, reason=finding)


def _scored(run):
    _evidence(run)
    card = score(run)
    assert card["status"] == "scored", card.get("reason")
    return card


def _counted(outcomes):
    """What the runner reports for a suite that ran out of time with these outcomes."""
    result = {"ok": True, "startup_error": None, "pytest_tail": "", "total": 0, "passed": 0, "by_tag": {}, "failed": [],
              "failed_tags": {}, "infrastructure": False, "app_fault": False, "timed_out": True}
    _summarise(outcomes, result)
    return result


def _write_quality(run, monkeypatch, files, failing=None):
    """Measure a project's final static quality. The stub answers as the real analysers do: only ruff accepts a
    project without files, and only mypy fails on a syntax error."""
    def analyser(uvx, tool, cwd, ok_codes=(0,)):
        name, sources = tool[0].split("==")[0], [a for a in tool if a.endswith(".py")]
        if name == failing or (name != "ruff" and not sources):
            raise RuntimeError(f"{name} exited 2")
        if name == "mypy" and UNPARSABLE in files.values():
            raise RuntimeError("mypy exited 2: error: invalid syntax  [syntax]")
        return {"radon": "{}", "ruff": "[]"}.get(name, "")
    monkeypatch.setattr(quality, "_run", analyser)
    app = run / "final-app"
    app.mkdir()
    for name, text in files.items():
        (app / name).write_text(text)
    (run / "quality-final.json").write_text(json.dumps(quality.quality(app)))


def _own_tests_do_not_load(run, why="ImportError: no module x"):
    data = stages()
    data["CR3"].update(broken=why,
                       outcomes=dict.fromkeys(data["CR3"]["features"], "baseline_failed"))
    (run / "test-evidence.json").write_text(json.dumps(summarize(data)))


def build_dead(run, monkeypatch):
    (run / "tests.json").write_text(json.dumps(DEAD))


def build_scorer_failed(run, monkeypatch):
    (run / "tests.json").write_text(json.dumps({**DEAD, "app_fault": False, "infrastructure": True}))


def build_cause_unclear(run, monkeypatch):
    (run / "tests.json").write_text(json.dumps({**DEAD, "app_fault": False}))


def build_hangs(run, monkeypatch):
    """The real hidden suite, collected but never answered. Collecting sends no requests."""
    results = run / "results.json"
    env = {**os.environ, "FG_CRS": "", "FG_BASE_URL": "http://127.0.0.1:9", "FG_RESULTS": str(results),
           "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "fg.tagplugin",
                    "-p", "no:cacheprovider", "--rootdir", str(HIDDEN_TESTS), str(HIDDEN_TESTS)],
                   env=env, cwd=HIDDEN_TESTS, check=True, capture_output=True, timeout=60)
    (run / "tests.json").write_text(json.dumps(_counted(json.loads(results.read_text()))))


def change_kills_app(cr):
    return lambda run, monkeypatch: _break(run, cr)


def change_hangs_app(run, monkeypatch):
    """Ten base tests were answered before the app hung, and the project's own tests hang with it."""
    tags = json.loads((run / "footprint-CR3.json").read_text())["hidden"]["by_tag"]
    outcomes = {f"{tag}-{i}": {"outcome": "passed" if tag == "base" and i < 10 else "collected", "tags": [tag]}
                for tag, row in tags.items() for i in range(row["total"])}
    _break(run, "CR3", hidden=_counted(outcomes))
    _own_tests_do_not_load(run, "the tests did not finish in 120 seconds")


def final_code(files):
    """The last change leaves these files, and an app that does not start."""
    def edit(run, monkeypatch):
        _write_quality(run, monkeypatch, files)
        _break(run, "CR5")
    return edit


def scorer_failed(run, monkeypatch):
    _break(run, "CR3", hidden={**DEAD, "app_fault": False, "infrastructure": True})


def cause_unclear(run, monkeypatch):
    _break(run, "CR3", hidden={**DEAD, "app_fault": False})


def quality_tool_failed(run, monkeypatch):
    _write_quality(run, monkeypatch, {"app.py": VALID}, failing="ruff")
    q = json.loads((run / "quality-final.json").read_text())
    assert q["ruff_issues"] is None and list(q["reasons"]) == ["ruff_issues"]


def tests_do_not_load(run, monkeypatch):
    _own_tests_do_not_load(run)


def _observed(run, good):
    """Everything the contract asserts about a run; each case names the facts that matter to it."""
    card, tests = score(run), json.loads((run / "tests.json").read_text())
    return {"status": card["status"], "build_tests": tests["total"],
            "loses_points": card["total"] is not None and card["total"] < good["total"],
            "cr3_correctness": card.get("stages", {}).get("CR3", {}).get("change_correctness"),
            "final_quality": score_v1(run)["final"]["static_quality"]["score"],
            "names_cr3": "CR3" in card.get("reason", "")}


ZERO_QUALITY = {"status": "scored", "final_quality": 0}


@pytest.mark.parametrize("case,expected", [
    pytest.param(build_dead, {"status": "below gate"}, id="build_dead"),
    pytest.param(build_scorer_failed, {"status": "incomplete"}, id="build_scorer_failed"),
    pytest.param(build_cause_unclear, {"status": "incomplete"}, id="build_cause_unclear"),
    pytest.param(build_hangs, {"status": "below gate", "build_tests": 82}, id="build_hangs", marks=broken_today("F5")),
    *[pytest.param(change_kills_app(cr), {"status": "scored", "loses_points": True}, id=f"change_kills_app-{cr}")
      for cr in CRS],
    pytest.param(change_hangs_app, {"status": "scored", "cr3_correctness": 0}, id="change_hangs_app",
                 marks=broken_today("F11")),
    pytest.param(final_code({"app.py": UNPARSABLE}), ZERO_QUALITY, id="only_file_unparsable"),
    pytest.param(final_code({"app.py": UNPARSABLE, "prices.py": VALID}), ZERO_QUALITY, id="one_file_unparsable"),
    pytest.param(final_code({"README.md": "# App\n"}), ZERO_QUALITY, id="no_source_left"),
    pytest.param(scorer_failed, {"status": "incomplete"}, id="scorer_failed"),
    pytest.param(cause_unclear, {"status": "incomplete"}, id="cause_unclear"),
    pytest.param(quality_tool_failed, {"status": "incomplete"}, id="quality_tool_failed"),
    pytest.param(tests_do_not_load, {"status": "incomplete", "names_cr3": True}, id="tests_do_not_load"),
])
def test_outcome(run, case, expected, monkeypatch):
    good = _scored(run)
    case(run, monkeypatch)
    seen = _observed(run, good)
    assert {k: seen[k] for k in expected} == expected, score(run).get("reason")


@broken_today("F1")
def test_an_unreliable_combination_is_never_declared_better(run):
    good = _scored(run)
    a = [dict(good, combo="A", run=i, total=t, v1=t) for i, t in enumerate((94.0, 96.0))]
    a += [dict(good, combo="A", run=i, total=None, v1=None, status="below gate") for i in (3, 4, 5)]
    b = [dict(good, combo="B", run=i, total=t, v1=t) for i, t in enumerate((89.0, 90.0, 90.0, 90.0, 91.0))]
    row = next(line for line in comparison(a + b).splitlines() if line.startswith("| A vs B |"))
    assert "-52.0" in row and "inconclusive" in row


@broken_today("F8")
def test_every_table_agrees_that_a_run_is_scored(run):
    md = comparison([dict(_scored(run), v1=None)])
    assert "| 1/1 |" in md and "incomplete" not in md.split("## Individual attempts")[1]
