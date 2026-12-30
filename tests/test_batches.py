import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from fg import batches, cli
from fg.batches import BatchError
from tests.test_eval_cli import openrouter, runs  # noqa: F401 (fixtures)

NOW = datetime(2026, 12, 26, 9)
ROOT = Path(cli.__file__).parents[1]


def add(root, combo, n, batch=None, done=True, cost=0.2, **meta):
    d = root / combo / str(n)
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({"done": done, **({"batch": batch} if batch else {})}))
    (d / "meta.yaml").write_text(yaml.safe_dump({
        "task_version": batches.TASK_VERSION, "cost_usd": cost, "simuser_cost_usd": 0.1, "maintainer": {"CR1": {"cost_usd": 0.1}},
        "reviewer": {"cost_usd": 0.2}, "reviewer_final": {"cost_usd": 0.2}, **meta}))
    if done:
        (d / "scorecard.json").write_text('{"status": "scored"}')
    return d


def start(root, combos=("x",), count=2, resume=None, new=False, yes=True, **kw):
    return batches.open_batch(root, {"x", "y"}, list(combos), count, resume, new, yes, NOW, **kw)


def test_every_start_is_a_new_batch_even_for_the_same_combo(tmp_path):
    first = start(tmp_path)
    assert first["name"] == "2026-12-26-a" and batches.missing(tmp_path, first) == {"x": 2}
    for n in (1, 2):
        add(tmp_path, "x", n, first["name"])
    second = start(tmp_path)
    assert second["name"] == "2026-12-26-b" and batches.missing(tmp_path, second) == {"x": 2}


def test_unfinished_batch_needs_a_choice(tmp_path):
    first = start(tmp_path)
    add(tmp_path, "x", 1, first["name"])
    with pytest.raises(BatchError, match="x: 1 left(.|\n)*--resume(.|\n)*--new"):
        start(tmp_path)
    again = start(tmp_path, combos=(), count=None, resume="")
    assert again == first and batches.missing(tmp_path, again) == {"x": 1}
    assert start(tmp_path, new=True)["name"] == "2026-12-26-b"
    assert start(tmp_path, combos=(), count=None, resume="2026-12-26-a") == first
    with pytest.raises(BatchError, match="as it was started"):
        start(tmp_path, resume="")
    with pytest.raises(BatchError, match="no batch named"):
        start(tmp_path, combos=(), count=None, resume="nope")


def test_invalid_and_other_runs_do_not_fill_a_batch(tmp_path):
    b = start(tmp_path)
    add(tmp_path, "x", 1)  # from before batches
    add(tmp_path, "x", 2, b["name"], outcome="crashed")
    add(tmp_path, "x", 3, b["name"], done=False)
    assert batches.missing(tmp_path, b) == {"x": 2}
    done, unfinished = batches.progress(tmp_path, b["name"], "x")
    assert done == 0 and [d.name for d in unfinished] == ["3"] and batches.batch_of(tmp_path / "x/1") == "earlier"


def test_a_rejected_run_is_replaced_not_resumed(tmp_path):
    b = start(tmp_path)
    d = add(tmp_path, "x", 1, b["name"], done=False, outcome="crashed")
    assert batches.progress(tmp_path, b["name"], "x") == (0, [d])  # nobody decided yet: retried
    (d / "review.yaml").write_text("invalid: the model stopped its own session\n")
    assert batches.progress(tmp_path, b["name"], "x") == (0, []) and batches.missing(tmp_path, b) == {"x": 2}


def test_set_aside_folders_are_ignored(tmp_path):
    b = start(tmp_path)
    add(tmp_path, "x", 1, b["name"])
    add(tmp_path, "x", "3-old", b["name"])
    assert batches.progress(tmp_path, b["name"], "x") == (1, [])
    assert "x: 1 to run, about $0.80" in batches.describe(tmp_path, b)


def test_cost_is_shown_and_must_be_accepted(tmp_path, capsys):
    add(tmp_path, "x", 1)  # 0.8 in all
    asked = []
    assert start(tmp_path, combos=("x", "y"), yes=False, ask=lambda q: asked.append(q)) is None
    err = capsys.readouterr().err
    assert asked and "x: 2 to run, about $1.60" in err and "y: 2 to run, about $1.60 (a guess" in err
    assert "4 runs, about $3.20" in err and batches.load(tmp_path) == []  # a no leaves nothing behind
    with pytest.raises(BatchError, match="--yes"):  # no terminal to answer
        start(tmp_path, yes=False)


def test_a_finished_batch_can_be_scored_again_without_asking(tmp_path):
    b = start(tmp_path, count=1)
    add(tmp_path, "x", 1, b["name"])
    assert start(tmp_path, combos=(), count=None, resume="", yes=False) == b


def test_a_finished_run_without_a_score_needs_scoring_not_a_new_run(tmp_path, capsys, monkeypatch):
    from fg.eval import pipeline
    old = start(tmp_path, count=1)
    d = add(tmp_path, "x", 1, old["name"])
    (d / "scorecard.json").write_text('{"status": "incomplete", "reason": "test evidence failed"}')
    new = start(tmp_path, count=1)
    add(tmp_path, "x", 2, new["name"])
    assert batches.missing(tmp_path, old) == {"x": 0} and batches.unscored(tmp_path, old) == [d]
    (d / "scorecard.json").unlink()
    assert batches.unscored(tmp_path, old) == [d]  # no scorecard at all is no score either
    assert start(tmp_path, combos=(), count=None, resume="", yes=False) == old  # free: nobody is asked
    assert "1 finished run has no score" in capsys.readouterr().err
    monkeypatch.setattr(pipeline, "RUNS", tmp_path)
    assert cli.main(["batch", "list"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert "needs scoring" in listed[0] and "  finished" in listed[1]


def test_batch_from_another_task_version_is_not_resumed(tmp_path, monkeypatch):
    start(tmp_path)
    monkeypatch.setattr(batches, "TASK_VERSION", 99)
    with pytest.raises(BatchError, match="task version"):
        start(tmp_path, combos=(), count=None, resume="")


def test_run_fills_only_its_batch(runs):  # noqa: F811
    root, calls = runs
    add(root, "claude-opus", 1)
    add(root, "claude-opus", 2, done=False)  # unfinished, but not this batch's
    add(root, "claude-opus", 3, "b1")
    add(root, "claude-opus", 4, "b1", done=False)
    assert cli.main(["run", "--combo", "claude-opus", "--batch", "b1", "--runs", "3"]) == 0
    assert [n for _, n, _ in calls] == [4, 5]
    assert batches.batch_of(root / "claude-opus/5") == "b1" and batches.batch_of(root / "claude-opus/1") == "earlier"
    calls.clear()
    assert cli.main(["run", "--combo", "claude-opus", "--batch", "b1", "--runs", "3"]) == 0 and calls == []


@pytest.mark.parametrize("where", ["record", "finished run", "unfinished run", "crashed run"])
def test_run_adds_nothing_to_a_batch_of_another_task(runs, capsys, where):  # noqa: F811
    root, calls = runs
    (root / ".batches").mkdir(parents=True)
    (root / ".batches/b1.json").write_text(json.dumps({"name": "b1", "combos": ["claude-opus"], "runs": 3, "created": "2026",
                                                       "task": 99 if where == "record" else batches.TASK_VERSION}))
    if where != "record":
        add(root, "claude-opus", 1, "b1", done=where == "finished run", task_version=99,
            **({"design": {"outcome": "crashed"}} if where == "crashed run" else {}))
    assert cli.main(["run", "--combo", "claude-opus", "--batch", "b1", "--runs", "3"]) == 2
    assert calls == [] and "task version 99" in capsys.readouterr().err


def test_an_unfinished_run_of_another_task_is_left_as_it_is(runs, capsys):  # noqa: F811
    root, calls = runs
    add(root, "claude-opus", 1, done=False, task_version=99)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 0
    assert [n for _, n, _ in calls] == [2] and "claude-opus/1 was started on task version 99" in capsys.readouterr().err
    assert cli.main(["run-step", str(root / "claude-opus/1"), "CR1"]) == 2 and len(calls) == 1


STUB = """#!/bin/bash
# stands in for uv: batch bookkeeping is real, everything that costs money or needs containers is not
shift 5
case "$1" in
  batch) exec {python} -m fg "$@" ;;
  run) echo "CALL $*"; exec {python} {fake} "$@" ;;
  *) echo "CALL $*" ;;
esac
"""
FAKE_RUN = """import json, os, sys
from pathlib import Path
from fg.batches import TASK_VERSION, progress
combo, batch, total = sys.argv[3], sys.argv[5], int(sys.argv[7])
stop = int(os.environ.get("STOP_AFTER", 99))
have = progress(Path("runs"), batch, combo)[0]
for i in range(total - have):
    if i == stop: sys.exit(3)
    n = 1 + len(list(Path("runs", combo).glob("[0-9]*")))
    d = Path("runs", combo, str(n)); d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({"done": True, "batch": batch}))
    (d / "meta.yaml").write_text(f"cost_usd: 0.5\\ntask_version: {TASK_VERSION}")
"""


def test_the_script_repeats_stops_and_resumes(tmp_path):
    import shutil
    for part in ("fg", "kit/eval", "kit/containers/agent", "scripts"):
        shutil.copytree(ROOT / part, tmp_path / part, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "bin").mkdir()
    (tmp_path / "fake.py").write_text(FAKE_RUN)
    (tmp_path / "bin/uv").write_text(STUB.format(python=sys.executable, fake=tmp_path / "fake.py"))
    (tmp_path / "bin/uv").chmod(0o755)

    def script(*args, **env):
        r = subprocess.run(["bash", str(tmp_path / "scripts/run_open_evals.sh"), *args], text=True, capture_output=True,
                           stdin=subprocess.DEVNULL, env={**os.environ, "FG_AWAKE": "1", "RUNS": "2", "PYTHONPATH":
                           str(tmp_path), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", **env})
        return r.returncode, r.stdout + r.stderr
    combos = ["pi-deepseek-1214", "claude-mistral-5-flash"]

    def count():
        return [len(list((tmp_path / "runs" / c).glob("[0-9]*"))) for c in combos]
    code, out = script(*combos)
    assert code == 2 and "--yes" in out and "CALL" not in out  # nobody accepted the cost
    (tmp_path / "taken.html").mkdir()
    for path in ("nowhere/report.md", "fg", "taken.md"):  # no such folder, a folder, and a page that would be one
        code, out = script("--yes", *combos, OUT=path)
        assert code == 1 and "cannot write" in out and "CALL" not in out and not (tmp_path / "runs/.batches").exists()
    code, out = script("--yes", *combos, STOP_AFTER="1")
    assert code == 3 and count() == [1, 0]
    code, out = script("--yes", *combos)
    assert code == 2 and "--resume" in out and count() == [1, 0]
    code, out = script("--resume", "--yes", RUNS="")
    assert code == 0 and count() == [2, 2] and "3 runs, about $1.50" in out
    calls = [ln for ln in out.splitlines() if ln.startswith("CALL evidence")]
    name = json.loads(next((tmp_path / "runs/.batches").iterdir()).read_text())["name"]
    assert calls == [f"CALL evidence runs --batch {name}", f"CALL evidence runs --acceptance --batch {name}"]
    assert f"--out=runs/batch-{name}.md --html=runs/batch-{name}.html" in out
    code, out = script("--yes", *combos)  # the same combinations again: a second full batch
    assert code == 0 and count() == [4, 4] and "--batch" in out
    assert len(list((tmp_path / "runs/.batches").iterdir())) == 2


@pytest.mark.parametrize("out,page", [("./report", "./report.html"), ("dir.v1/result", "dir.v1/result.html"),
                                      ("a.html", "a.html.html"), ("dir.v1/b.md", "dir.v1/b.html")])
def test_the_web_page_goes_beside_the_report(tmp_path, out, page):
    text = (ROOT / "scripts/run_open_evals.sh").read_text()
    line = next(ln for ln in text.splitlines() if ln.startswith("HTML="))
    r = subprocess.run(["bash", "-c", f'OUT="$1"; {line}\necho "$HTML"', "_", out], text=True, capture_output=True)
    assert r.stdout.strip() == page


def test_a_batch_is_not_finished_with_another_setup(tmp_path):
    old, new = {"x": {"reply_limit": 32000}}, {"x": {"reply_limit": 131072}}
    batch = start(tmp_path, setups=old)
    assert batch["setups"] == old and start(tmp_path, combos=(), count=None, resume="", setups=old)["name"] == batch["name"]
    with pytest.raises(BatchError, match="setup"):
        start(tmp_path, combos=(), count=None, resume="", setups=new)
    for n in (1, 2):
        add(tmp_path, "x", n, batch["name"])
    start(tmp_path, combos=(), count=None, resume="", setups=new)  # only its scoring is left
