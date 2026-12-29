"""What a set with hard changes switches on, on the made-up set."""
from fg import KIT, PRIVATE, changes, kit_file
from fg import footprint as module
from fg.footprint import footprint
from fg.validate import reference_at
from test_footprint import FIX, commit, git, make_repo


def test_the_set_in_use_decides():
    from fg import evidence, score, scoring
    from fg.eval import pipeline, steps
    from fg.run_artifacts import TASK_VERSION
    assert PRIVATE.name == "hard-set" and TASK_VERSION == 90
    assert all(m.CRS is changes.CRS for m in (score, scoring, evidence, steps, pipeline)) and len(changes.CRS) == 6
    assert changes.HARD == {"CR4", "CR5", "CR6"} and changes.stages()[0] == [] and changes.stages()[-1] == changes.CRS


def test_a_set_replaces_the_files_it_brings_and_only_those():
    assert kit_file("scoring/points.yaml").parent.parent == PRIVATE
    assert kit_file("task/contract.md") == KIT / "task/contract.md"


def test_each_stage_holds_no_later_change(tmp_path):
    for n, stage in ((3, "before the hard changes"), (4, "CR4"), (6, "CR6")):
        assert stage in (reference_at(changes.CRS[:n], tmp_path / str(n)) / "app.py").read_text()


def test_only_hard_changes_get_the_version_before(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, FIX / "tiny_app")
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "app.py").write_text("NEW = 1\n")
    second = commit(repo, "change")
    seen = []

    def fake(app, crs, tests_dir, previous):
        seen.append([(app / "app.py").read_text() == "NEW = 1\n", previous and "NEW" in (previous / "app.py").read_text()])
        return {}
    monkeypatch.setattr(module, "run_hidden_tests", fake)
    footprint(repo, first, second, ["CR1"])
    footprint(repo, first, second, ["CR1", "CR2", "CR3", "CR4"])
    assert seen == [[True, None], [True, False]]
