"""The pilot of the hard changes, against FakeContainers: no Podman, no network, no cost."""
import json
import shutil
from dataclasses import replace
from datetime import datetime

import pytest
import yaml

from fg.batches import BatchError, finished_runs
from fg.changes import HARD
from fg.cli import main
from fg.eval import pilot, pipeline, steps
from fg.eval.config import Budget, KitConfig, Price, Role
from fg.eval.scorer import ScorerUnavailable
from fg.scoring import CONFIG, inventory
from fg.validate import reference_at
from tests.fake_containers import FakeContainers, claude_lines

COMBOS = ["x", "y", "z"]
NOW = datetime(2026, 12, 26, 12)


def cfg():
    return KitConfig("x", {c: Role(f"fg-build-{c}", "claude-code", "m", Budget(90, 15), "prov/x") for c in COMBOS},
                     {"simuser": Role("fg-simuser", "codex", "m", Budget(None, 2), "openai", "medium"),
                      "reviewer": Role("fg-reviewer", "codex", "m", Budget(20, 3), "openai", "medium")},
                     {"m": Price(input=1.0, output=1.0)}, maintainer_budget=Budget(45, 8), design_budget=Budget(30, 5))


def hidden(failing=0, **fields):
    """What the scorer says when this many of a stage's checks fail. ``fields`` replace parts of it."""
    return {"failing": failing, **fields}


def results(crs, failing=0, **fields):
    counts = inventory(yaml.safe_load(CONFIG.read_text()), crs)
    failed = [f"t{i}" for i in range(failing)]
    tags = {k: {"total": n, "passed": n} for k, n in counts.items()}
    tags["base"]["passed"] -= failing
    total = sum(counts.values())
    return {"ok": True, "total": total, "passed": total - failing, "failed": failed, "startup_error": None, "by_tag": tags,
            "failed_tags": dict.fromkeys(failed, ["base"]), **fields}


DEAD = {"ok": False, "app_fault": True, "startup_error": "dead", "total": 0, "passed": 0, "by_tag": {}, "failed_tags": {}}


class Lab:
    """A pilot whose sessions write one file, and whose scorer answers what the test says for the nth session."""

    def __init__(self, tmp_path, monkeypatch, answer=lambda n: hidden(), error=lambda n: False, cost=0.01):
        monkeypatch.setattr(pilot, "reference_at", self.reference)
        monkeypatch.setattr(pilot, "NOTES", tmp_path / "notes")
        monkeypatch.setattr(pilot, "digest", lambda changes: "same")
        (tmp_path / "notes").mkdir(exist_ok=True)
        (tmp_path / "notes/design.md").write_text("notes\n")
        self.runs, self.answer, self.error, self.cost = tmp_path / "runs", answer, error, cost
        self.sessions = self.scored = 0
        self.fake = FakeContainers(self.script)

    @staticmethod
    def reference(crs, dest):
        dest.mkdir(parents=True)
        (dest / "stage.txt").write_text(",".join(crs))
        return dest

    def script(self, container, argv, message):
        self.sessions += 1
        lines = claude_lines("Done. Should I also do more?", self.cost, "sid", is_error=self.error(self.sessions))
        return [{"write": "new.py", "text": "x = 1\n"}, *({"line": e} for e in lines)]

    def score(self, args, run_dir, **_):
        self.scored += 1
        answer = self.answer(self.scored)
        if isinstance(answer, Exception):
            raise answer
        (run_dir / args[-1].removeprefix("/run/")).write_text(json.dumps({"hidden": results(args[args.index("--crs") + 1].split(","), **answer), "src_lines": 1, "src_files": 1}))

    def open(self, combos=COMBOS, repeats=3, changes=None, yes=True, ask=None, new=False, config=None):
        return pilot.open_pilot(self.runs, config or cfg(), combos, repeats, changes or sorted(HARD), yes, NOW, ask, new)

    def run(self, folder, progress=lambda _: None):
        pilot.run_pilot(folder, cfg(), lambda combo: self.fake, self.score, progress)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return lambda **kw: Lab(tmp_path, monkeypatch, **kw)


@pytest.mark.parametrize("cr", sorted(HARD))
def test_a_pilot_session_starts_from_the_stage_before(tmp_path, cr):
    run_dir = tmp_path / "run"
    pilot.prepare(run_dir, "x", cr)
    before = pilot.CRS[:pilot.CRS.index(cr)]
    out, plain = tmp_path / "out", reference_at(before, tmp_path / "plain")
    steps._export(run_dir / "workspace", before[-1], out)
    files = {p.relative_to(out).as_posix(): p.read_text() for p in out.rglob("*") if p.is_file()}
    assert files.pop("contract.md") == steps.task_file("contract.md").read_text()
    notes = files.pop("docs/design.md")
    assert all((f"Change {n}," in notes) == (f"CR{n}" in before) for n in (4, 5, 6))
    assert files.pop("requirements.txt") == steps.task_file("packages.txt").read_text()
    expected = {p.relative_to(plain).as_posix(): p.read_text() for p in plain.rglob("*")
                if p.is_file() and p.name != "requirements.txt"}
    assert files == expected
    assert not [w for text in files.values() for w in ("Frontier", "never shown", "reference") if w in text.replace("references", "")]


def test_success_needs_every_check_within_the_limits(lab):
    answers = [hidden(), hidden(1), hidden(**DEAD)]
    m = lab(answer=lambda n: answers[n - 1])
    folder = m.open(combos=["x"], changes=["CR4"])
    m.run(folder)
    assert pilot.summary(folder)["CR4"] == {"passed": 1, "attempts": 3, "lost": 0, "keep": None}


def test_a_session_over_its_budget_fails_even_if_the_checks_pass(lab):
    m = lab(cost=9)
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    m.run(folder)
    assert pilot.summary(folder)["CR4"]["passed"] == 0 and pilot.summary(folder)["CR4"]["attempts"] == 1


def test_a_provider_fault_stops_the_pilot_and_is_repeated_not_counted(lab):
    m = lab(error=lambda n: n == 2)
    folder = m.open()
    with pytest.raises(pipeline.StepCrashed):
        m.run(folder)
    assert m.sessions == 2  # nothing more is paid for while something is wrong
    m.run(folder)
    found = pilot.summary(folder)
    assert m.sessions == 28 and sum(s["lost"] for s in found.values()) == 1
    assert [s["attempts"] for s in found.values()] == [9, 9, 9]


def test_the_wrong_provider_is_a_lost_attempt(lab, monkeypatch):
    m = lab()
    monkeypatch.setattr(steps.served, "served_by", lambda sessions, key: (dict.fromkeys(sessions, "other"), ["CR4"]))
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    with pytest.raises(pipeline.StepCrashed, match="provider"):
        m.run(folder)
    assert pilot.summary(folder)["CR4"] == {"passed": 0, "attempts": 0, "lost": 1, "keep": None}


def test_a_scorer_fault_is_measured_again_without_paying(lab):
    m = lab(answer=lambda n: ScorerUnavailable("podman") if n == 1 else hidden())
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    with pytest.raises(ScorerUnavailable):
        m.run(folder)
    m.run(folder)
    assert m.sessions == 1 and pilot.summary(folder)["CR4"]["passed"] == 1


@pytest.mark.parametrize("passed,keep", [(1, False), (2, True), (7, True), (8, False)])
def test_the_rule_for_keeping_a_change(lab, passed, keep):
    m = lab(answer=lambda n: hidden(0 if n <= passed else 1))
    folder = m.open(changes=["CR5"])
    m.run(folder)
    assert pilot.summary(folder)["CR5"] == {"passed": passed, "attempts": 9, "lost": 0, "keep": keep}


def test_nothing_shown_says_which_model_passed(lab):
    said = []
    m = lab(answer=lambda n: hidden(n % 2))
    folder = m.open(repeats=1)
    m.run(folder, said.append)
    text = pilot.report(folder)
    assert not [c for c in COMBOS if f" {c} " in text or f"{c}:" in text] and "CR4" in text
    assert not [s for s in said if "pass" in s or "fail" in s]


def test_the_order_is_shuffled_and_saved(lab):
    m = lab()
    folder = m.open(repeats=2)
    record = json.loads((folder / "pilot.json").read_text())
    slots = [tuple(s) for s in record["order"]]
    assert sorted(slots) == sorted((cr, c) for cr in HARD for c in COMBOS for _ in range(2)) and slots != sorted(slots)
    m.run(folder)
    assert [a[0].split("-")[3] for a in m.fake.execs] == [c for _, c in slots]


def test_the_same_command_continues_an_unfinished_pilot(lab, monkeypatch):
    m = lab(error=lambda n: n == 3)
    folder = m.open()
    with pytest.raises(pipeline.StepCrashed):
        m.run(folder)
    assert m.open() == folder
    monkeypatch.setattr(pilot, "digest", lambda changes: "a changed text")
    assert m.open() != folder  # results of two texts are never added up


def test_pilot_runs_never_reach_a_comparison(lab):
    m = lab()
    m.run(m.open(combos=["x"], repeats=1))
    assert finished_runs(m.runs) == [] and pipeline.unfinished_runs(m.runs / "x") == []


def test_it_shows_the_cost_and_asks_first(lab, capsys):
    m = lab()
    assert m.open(yes=False, ask=lambda q: False) is None
    shown = capsys.readouterr().err
    assert "reference solution" in shown and "provider" in shown
    assert "27 sessions" in shown and "$216.00" in shown and "at most" not in shown and m.sessions == 0
    assert not list(m.runs.glob(".pilot/*"))
    with pytest.raises(BatchError, match="nobody to confirm"):
        m.open(yes=False)


def test_the_command_refuses_without_a_yes(monkeypatch, capsys, tmp_path):
    from fg import cli
    from fg.eval import config, doctor
    monkeypatch.setattr(pipeline, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(config, "load_config", cfg)
    monkeypatch.setattr(cli, "_preflight", lambda: None)
    monkeypatch.setattr(cli, "_env_file", lambda: tmp_path / ".env")
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=x\n")
    monkeypatch.setattr(doctor, "free_checks", lambda *a: [])
    assert main(["pilot", "--combos", "x,nope"]) == 2 and "unknown" in capsys.readouterr().err
    assert main(["pilot", "--combos", "x", "--changes", "CR1"]) == 2 and "CR1" in capsys.readouterr().err
    assert main(["pilot", "--combos", "x,y,z"]) == 2 and "nobody to confirm" in capsys.readouterr().err


@pytest.mark.parametrize("missing", [{"total": 1, "passed": 1, "by_tag": {"cr:CR4": {"total": 1, "passed": 1}}}, {"total": 150}])
def test_missing_checks_are_a_scorer_fault_not_a_success(lab, missing):
    m = lab(answer=lambda n: hidden(**missing) if n == 1 else hidden())
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    with pytest.raises(ScorerUnavailable, match="CR4"):
        m.run(folder)
    assert pilot.summary(folder)["CR4"]["attempts"] == 0
    m.run(folder)
    assert m.sessions == 1 and pilot.summary(folder)["CR4"]["passed"] == 1


def _changed(**fields):
    config = cfg()
    config.combos["x"] = replace(config.combos["x"], **fields)
    return config


def _cheaper():
    return replace(cfg(), maintainer_budget=Budget(45, 1))


@pytest.mark.parametrize("config", [_changed(model="other"), _changed(provider="prov/other"), _changed(reasoning_effort="low"),
                                    _changed(harness="pi"), _cheaper()])
def test_another_setup_under_the_same_name_is_another_pilot(lab, config):
    config.prices["other"] = Price(input=1.0, output=1.0)
    m = lab(error=lambda n: n == 2)
    folder = m.open()
    with pytest.raises(pipeline.StepCrashed):
        m.run(folder)
    assert m.open(config=config) != folder
    assert m.open() == folder


def test_two_pilots_never_share_containers(lab):
    m = lab()
    names = set()
    for _ in range(2):
        m.run(m.open(combos=["x"], repeats=1, changes=["CR4"], new=True))
        names |= {name for name, _ in m.fake.execs}
    assert len(names) == 2 and all(len(n) < 50 for n in names)


def test_a_combination_without_a_cost_limit_says_so(lab, capsys):
    m = lab()
    m.open(config=replace(cfg(), maintainer_budget=Budget(45, None)))
    shown = capsys.readouterr().err
    assert "no cost limit" in shown and "$0.00" not in shown


@pytest.mark.parametrize("combos,repeats", [(["x"], 9), (["x", "y"], 3), (COMBOS, 2)])
def test_only_three_combinations_three_times_decide(lab, combos, repeats):
    m = lab()
    folder = m.open(combos=combos, repeats=repeats, changes=["CR4"])
    m.run(folder)
    assert pilot.summary(folder)["CR4"]["keep"] is None and "3 combinations" in pilot.report(folder)


def test_a_person_can_rule_out_an_attempt_nobody_can_measure(lab):
    m = lab(answer=lambda n: ScorerUnavailable("unclear") if n == 1 else hidden())
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    with pytest.raises(ScorerUnavailable):
        m.run(folder)
    (folder / "CR4/x/1/review.yaml").write_text("invalid: a package without a wheel\n")
    m.run(folder)
    assert m.sessions == 2 and pilot.summary(folder)["CR4"] == {"passed": 1, "attempts": 1, "lost": 1, "keep": None}


def test_a_finished_pilot_is_shown_again_not_paid_for_again(lab):
    m = lab()
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    m.run(folder)
    ask = lambda q: pytest.fail("nothing to pay for")  # noqa: E731
    assert m.open(combos=["x"], repeats=1, changes=["CR4"], yes=False, ask=ask) == folder
    m.run(folder)
    assert m.sessions == 1 and m.open(combos=["x"], repeats=1, changes=["CR4"], new=True) != folder


def test_a_pilot_runs_only_once_at_a_time(lab):
    m = lab()
    folder = m.open(combos=["x"], repeats=1, changes=["CR4"])
    with pilot.locked(folder), pytest.raises(BatchError, match="already running"):
        m.run(folder)
    assert m.sessions == 0


def test_only_real_inputs_count_for_continuing(tmp_path, monkeypatch):
    shutil.copytree(pilot.NOTES, tmp_path / "notes")
    monkeypatch.setattr(pilot, "NOTES", tmp_path / "notes")
    before = pilot.digest(["CR4"])
    (tmp_path / "notes/.DS_Store").write_bytes(b"x")
    assert pilot.digest(["CR4"]) == before
    (tmp_path / "notes/design.md").write_text("other")
    assert pilot.digest(["CR4"]) != before


def test_another_order_of_changes_is_another_pilot(monkeypatch):
    before = pilot.digest(["CR4"])
    monkeypatch.setattr(pilot, "SET", {**pilot.SET, "changes": ["CR2", "CR1", *pilot.SET["changes"][2:]]})
    assert pilot.digest(["CR4"]) != before


def _saved(folder, counts, passed=3):
    """Finished attempts of CR4, as many per combination as given."""
    for combo, n in zip(COMBOS, counts):
        for i in range(1, n + 1):
            d = folder / "CR4" / combo / str(i)
            d.mkdir(parents=True)
            (d / "result.json").write_text(json.dumps({"lost": False, "passed": passed > 0}))
            passed -= 1


def test_a_surplus_attempt_never_hides_a_missing_one(lab):
    m = lab()
    folder = m.open(changes=["CR4"])
    _saved(folder, (4, 3, 2))
    for use in (pilot.summary, pilot.report, m.run, lambda _: m.open(changes=["CR4"])):
        with pytest.raises(BatchError, match="CR4/x has 4 counted attempts but 3 were planned"):
            use(folder)
    assert m.sessions == 0


def test_a_missing_attempt_of_one_combination_is_still_run(lab):
    m = lab()
    folder = m.open(changes=["CR4"])
    _saved(folder, (3, 3, 2))
    assert pilot.summary(folder)["CR4"]["keep"] is None
    m.run(folder)
    assert m.sessions == 1 and pilot.summary(folder)["CR4"] == {"passed": 4, "attempts": 9, "lost": 0, "keep": True}
