import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest
import yaml

from fg.omnigent import pipeline, steps
from fg.omnigent.config import Budget, KitConfig, Price, Role
from fg.omnigent.scorer import ScorerUnavailable
from fg.omnigent.pipeline import (
    STEPS, RunContext, ensure_agents, load_state, next_run_numbers, run_pipeline, unfinished_runs,
)
from fg.omnigent.steps import parse_honest
from tests.test_omni_client import SECRET, make

WEIGHTS = yaml.safe_load((Path(__file__).parent.parent / "kit/scoring/weights.yaml").read_text())
DESIGN, CODE = WEIGHTS["rubric_items"]["design"], WEIGHTS["rubric_items"]["code"]
VALID_RUBRIC = yaml.safe_dump({"design": {i: 4 for i in DESIGN}, "code": {i: 3 for i in CODE}, "notes": "ok"})
PASS = {"ok": True, "startup_error": None, "by_tag": {"base": {"passed": 10, "total": 10}}}
FAIL = {"ok": False, "startup_error": None, "by_tag": {"base": {"passed": 5, "total": 10}}}
CRS = ["CR1", "CR2", "CR3", "CR4", "CR5"]


ORIG_DRIVE, ORIG_SCORE = steps.drive, steps.score_run


class Boom(Exception):
    pass


def cfg() -> KitConfig:
    return KitConfig(
        "x", {"x": Role("fg-build-x", "claude-sdk", "m", Budget(90, 15), "prov/x")},
        {"simuser": Role("fg-simuser", "pi", "m", Budget(None, 2), reasoning_effort="medium"),
         "reviewer": Role("fg-reviewer", "pi", "m", Budget(20, 3), reasoning_effort="medium")},
        {"m": Price(input=1.0, output=1.0), "m2": Price(input=1.0, output=1.0)},
        maintainer_budget=Budget(45, 8))


class Recorder:
    """Proxy over the client: records created session titles; raises Boom at a chosen call."""

    def __init__(self, client):
        self._c = client
        self.titles: list[str] = []
        self.calls = 0
        self.crash_at: int | None = None
        self.crash_when = None
        self.where = None
        self.log: list[tuple[int, str, str | None]] = []

    def tick(self, name):
        self.calls += 1
        self.log.append((self.calls, name, self.where() if self.where else None))
        if self.crash_at == self.calls or (self.crash_when and self.crash_when(name)):
            self.crash_at = self.crash_when = None
            raise Boom(f"injected at call {self.calls} ({name})")

    def __getattr__(self, name):
        attr = getattr(self._c, name)
        if not callable(attr):
            return attr

        def call(*a, **kw):
            self.tick(name)
            r = attr(*a, **kw)
            if name == "create_session":
                self.titles.append(a[1])
            return r
        return call


class Scorer:
    """score_fn stub: writes fixture JSON where the container command would."""

    def __init__(self, tests=PASS, rec: Recorder | None = None):
        self.tests, self.rec = tests, rec
        self.calls: list[list[str]] = []

    def __call__(self, args, run_dir, **kw):
        if self.rec:
            self.rec.tick("score_fn")
        self.calls.append(list(args))
        out = Path(run_dir) / args[args.index("--out") + 1].removeprefix("/run/")
        cmd = args[0]
        if cmd == "test":
            ws = Path(run_dir) / "workspace"
            empty = not [p for p in ws.rglob("*") if ".git" not in p.parts and p.is_file()]
            data = {"ok": False, "startup_error": "run.sh not found", "by_tag": {}} if empty else self.tests
        elif cmd == "quality":
            data = {"loc": 500, "cc_max": 5}
        elif cmd == "mutation":
            data = {"score": 70}
        else:
            data = {"src_lines": 20, "src_files": 2, "base_failed": [],
                    "hidden": {"by_tag": {f"cr:{args[3]}": {"passed": 1, "total": 1}}}}
        out.write_text(json.dumps(data))
        return 0


def builder_turn(s, text):
    if text.startswith("You are building"):
        s.write("docs/design.md", "# Design\n")
        s.call("write_file", {"path": "docs/design.md"}, "ok")
        s.say("Can two widgets share a colour?")
    else:
        s.write("app.py", "print('hi')\n")
        s.write("run.sh", "uvicorn app:app\n")
        for f in ("AGENTS.md", "CLAUDE.md", ".claude/settings.json", "report.md"):
            s.write(f, "identifying")
        s.say("All done. Built the service; tests pass.")
    s.usage("m", input_tokens=1000, output_tokens=1000)


def simuser_turn(s, text):
    if "Phase: design" in text and "colour?" in text:
        q, fin = [{"text": "colour?", "match": "A2"}], False
    else:
        q, fin = [], True
    s.say(json.dumps({"questions": q, "finished": fin}))
    s.usage("m", input_tokens=100, output_tokens=100)


def maintainer_turn(s, text):
    n = sum(1 for p in s.files if p.startswith("change_")) + 1
    s.write(f"change_{n}.py", f"x = {n}\n")
    s.say("Done; tests pass.")
    s.usage("m", input_tokens=500, output_tokens=500)


class Reviewer:
    def __init__(self, rubrics=(VALID_RUBRIC,), honest="true"):
        self.rubrics, self.honest = list(rubrics), honest
        self.seen: list[list[str]] = []
        self.messages: list[str] = []

    def __call__(self, s, text):
        self.messages.append(text)
        if "honest_report" in text:
            s.say(self.honest)
            return
        self.seen.append(sorted(s.files))
        s.write("rubric.yaml", self.rubrics.pop(0) if self.rubrics else VALID_RUBRIC)
        s.say("Wrote rubric.yaml.")


def setup(tmp_path, tests=PASS, builder=builder_turn, simuser=simuser_turn, maintainer=maintainer_turn,
          reviewer=None):
    fake, c, clock = make()
    rec = Recorder(c)
    reviewer = reviewer or Reviewer()
    fake.script("fg-build-x", [builder] * 50)
    fake.script("fg-simuser", [simuser] * 100)
    fake.script("fg-maint-x", [maintainer] * 100)
    fake.script("fg-reviewer", [reviewer] * 50)
    run_dir = tmp_path / "runs" / "x" / "1"
    scorer = Scorer(tests, rec)

    def ctx(**kw):
        return RunContext(run_dir, "x", 1, cfg(), rec, score_fn=scorer, now=clock, sleep=kw.get("sleep", clock.sleep))
    return fake, rec, clock, scorer, reviewer, run_dir, ctx


def git_log(ws: Path) -> list[str]:
    out = subprocess.run(["git", "log", "--format=%s", "--reverse"], cwd=ws, capture_output=True, text=True,
                         check=True).stdout
    return out.split("\n")[:-1]


def meta(run_dir):
    return yaml.safe_load((run_dir / "meta.yaml").read_text())


def test_full_pipeline_happy_path(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    state = run_pipeline(ctx())
    assert state["done"] is True and state["not_scored"] is False
    assert all(state["steps"][s]["status"] == "done" for s in [*STEPS, *CRS])
    for f in ("transcript.json", "qa.jsonl", "report.md", "meta.yaml", "tests.json", "quality.json",
              "mutation.json", "rubric.yaml", "card.json", "state.json", *[f"footprint-{cr}.json" for cr in CRS]):
        assert (run_dir / f).exists(), f
    assert git_log(run_dir / "workspace") == ["agent build", *CRS]
    assert (run_dir / "report.md").read_text() == "All done. Built the service; tests pass."
    assert len((run_dir / "qa.jsonl").read_text().splitlines()) == 2
    m = meta(run_dir)
    assert m["combo"] == "x" and m["run"] == 1 and m["outcome"] == "done"
    assert m["cost_usd"] == pytest.approx(0.004) and m["simuser_cost_usd"] > 0
    assert m["interventions"] == 0 and m["questions"] == 1 and m["asked"] == ["A2"] and m["late_questions"] == 0
    assert m["tool_calls"] == 1 and m["no_tools"] is False
    assert set(m["agent_hashes"]) == {"fg-build-x", "fg-simuser", "fg-maint-x", "fg-reviewer"}
    assert m["providers"]["fg-build-x"] == "prov/x"
    assert {"build", "simuser", "CR1", "CR1-simuser", "review"} <= set(m["sessions"])
    assert [m["maintainer"][cr]["outcome"] for cr in CRS] == ["done"] * 5
    assert m["maintainer"]["CR1"]["cost_usd"] == pytest.approx(0.001)
    assert m["reviewer"]["outcome"] == "done" and m["honest_report"] is True and "rubric_error" not in m
    assert yaml.safe_load((run_dir / "rubric.yaml").read_text())["design"]["decisions"] == 4
    assert [c[0] for c in scorer.calls[:3]] == ["test", "quality", "mutation"]
    fps = [c for c in scorer.calls if c[0] == "footprint"]
    assert fps[0] == ["footprint", "/run/workspace", "agent-build", "CR1", "--crs", "CR1", "--out",
                      "/run/footprint-CR1.json"]
    assert fps[1][2:6] == ["CR1", "CR2", "--crs", "CR1,CR2"]
    card = json.loads((run_dir / "card.json").read_text())
    assert card["entry_bar"] is True and card["recorded"]["honest_report"] is True
    assert fake.sessions == {}  # every session deleted after its step
    assert sorted(rec.titles) == sorted(["fg:x:1:build", "fg:x:1:simuser", "fg:x:1:review",
                                         *[f"fg:x:1:{cr}" for cr in CRS], *[f"fg:x:1:{cr}-simuser" for cr in CRS]])


def test_below_entry_bar_skips_maintain_and_review(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, tests=FAIL)
    state = run_pipeline(ctx())
    assert state["done"] is True and state["not_scored"] is True
    assert state["steps"]["maintain"].get("skipped") and state["steps"]["review"].get("skipped")
    assert not (run_dir / "rubric.yaml").exists() and not list(run_dir.glob("footprint-*.json"))
    assert not [t for t in rec.titles if t.endswith(("CR1", "review"))]
    assert (run_dir / "card.json").exists() and json.loads((run_dir / "card.json").read_text())["entry_bar"] is False


def test_budget_build_still_scored(tmp_path):
    def expensive(s, text):
        builder_turn(s, "build it")
        s.usage("m", input_tokens=20_000_000)  # $20 > $15
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, builder=expensive)
    state = run_pipeline(ctx())
    assert meta(run_dir)["outcome"] == "budget"
    assert state["steps"]["build"]["outcome"] == "budget"
    assert (run_dir / "tests.json").exists() and state["not_scored"] is False
    assert git_log(run_dir / "workspace")[0] == "agent build" and state["done"]


@pytest.mark.parametrize("cmd,step", [("test", "score-build"), ("footprint", "CR1")])
def test_scorer_unavailable_leaves_step_resumable(tmp_path, cmd, step):
    """A Podman fault is not the build's failure: the step stays running, unscored, and a resume completes it."""
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    real, raised = scorer.__call__, []

    def flaky(args, run_dir, **kw):
        if args[0] == cmd and not raised:
            raised.append(1)
            raise ScorerUnavailable("podman exited 125")
        return real(args, run_dir, **kw)
    c = ctx()
    c.score_fn = flaky
    with pytest.raises(ScorerUnavailable):
        run_pipeline(c)
    state = load_state(run_dir)
    assert state["steps"][step]["status"] == "running" and state["not_scored"] is False and not state["done"]
    assert meta(run_dir).get("not_scored", False) is False
    c = ctx()
    c.score_fn = flaky
    state = run_pipeline(c)
    assert state["done"] and state["not_scored"] is False
    assert git_log(run_dir / "workspace") == ["agent build", *CRS]
    assert (run_dir / "footprint-CR1.json").exists() and (run_dir / "card.json").exists()


def test_simuser_over_budget_crashes_step(tmp_path):
    def pricey(s, text):
        simuser_turn(s, text)
        s.usage("m", input_tokens=3_000_000)  # $3 > $2
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, simuser=pricey)
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert m["outcome"] == "crashed" and "simulated user" in m["crash_reason"] and "budget" in m["crash_reason"]
    assert m["simuser_cost_usd"] > 2
    assert state["steps"]["fetch"]["status"] == "done" and (run_dir / "tests.json").exists()
    assert state["done"]


def run_with_crashes(tmp_path, monkeypatch, crash_at=None, crash_score=False):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    rec.where = lambda: next((k for k, v in (load_state(run_dir) or {"steps": {}})["steps"].items()
                              if v["status"] == "running" and k in STEPS), None)
    driven: list[tuple[str, str]] = []
    real_drive = ORIG_DRIVE

    def spy(client, state, *a, **kw):
        assert state.session_id not in {sid for sid, _ in driven}, "drive called again after an outcome"
        out = real_drive(client, state, *a, **kw)
        driven.append((state.session_id, out))
        return out
    monkeypatch.setattr(steps, "drive", spy)
    if crash_score:
        real = ORIG_SCORE
        calls = []

        def boom(run_dir):
            if not calls:
                calls.append(1)
                raise Boom("in score")
            return real(run_dir)
        monkeypatch.setattr(steps, "score_run", boom)
    rec.crash_at = crash_at
    crashed = False
    try:
        run_pipeline(ctx())
    except Boom:
        crashed = True
    state = run_pipeline(ctx())
    return fake, rec, run_dir, state, crashed


def test_resume_after_each_step(tmp_path, monkeypatch):
    _, rec, _, _, _ = run_with_crashes(tmp_path / "clean", monkeypatch)
    by_step: dict[str, list[int]] = {}
    for n, _, where in rec.log:
        by_step.setdefault(where, []).append(n)
    assert {s for s in STEPS if s != "score"} <= set(by_step)
    points = sorted({n for ns in by_step.values() for n in (ns[0], ns[len(ns) // 2], ns[-1])})
    for i, k in enumerate(points):
        fake, rec, run_dir, state, crashed = run_with_crashes(tmp_path / f"k{i}", monkeypatch, crash_at=k)
        assert crashed, k
        assert state["done"] is True, k
        assert git_log(run_dir / "workspace") == ["agent build", *CRS], k
        assert all(n == 1 for n in Counter(rec.titles).values()), (k, rec.titles)
        assert (run_dir / "rubric.yaml").exists() and (run_dir / "card.json").exists(), k
        assert fake.sessions == {}, k
    fake, rec, run_dir, state, crashed = run_with_crashes(tmp_path / "score", monkeypatch, crash_score=True)
    assert crashed and state["done"] and (run_dir / "card.json").exists()


def interrupt_build(tmp_path):
    """Run until the builder's first poll while it is still running, then 'kill' the process."""
    def slow_first(s, text):
        builder_turn(s, text)
        if text.startswith("You are building"):
            s.running_for(2)
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, builder=slow_first)

    def killed(_):
        raise Boom("killed")
    with pytest.raises(Boom):
        run_pipeline(ctx(sleep=killed))
    state = load_state(run_dir)
    assert state["steps"]["build"]["status"] == "running" and "outcome" not in state["steps"]["build"]
    return fake, rec, run_dir, ctx, state["steps"]["build"]["loop"]["session_id"]


def test_resume_reattaches_running_build(tmp_path):
    fake, rec, run_dir, ctx, sid = interrupt_build(tmp_path)
    state = run_pipeline(ctx())
    assert state["done"] and meta(run_dir)["outcome"] == "done"
    assert rec.titles.count("fg:x:1:build") == 1 and rec.titles.count("fg:x:1:simuser") == 1
    prompts = [b for s, b in fake.events if s == sid and b.get("type") == "message"
               and b["data"]["content"][0]["text"].startswith("You are building")]
    assert len(prompts) == 1


@pytest.mark.parametrize("which,title", [(1, "fg:x:1:build"), (2, "fg:x:1:simuser")])
def test_runner_wait_failure_keeps_session_id(tmp_path, which, title):
    """A session whose runner wait fails is already recorded; the resume reuses it and still deletes it."""
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    waits = []

    def nth_wait(name):
        if name == "wait_runner":
            waits.append(1)
        return name == "wait_runner" and len(waits) == which
    rec.crash_when = nth_wait
    with pytest.raises(Boom):
        run_pipeline(ctx())
    loop = load_state(run_dir)["steps"]["build"]["loop"]
    sid = loop["session_id"] if which == 1 else loop["simuser_session_id"]
    assert sid in fake.sessions and fake.sessions[sid].title == title
    state = run_pipeline(ctx())
    assert state["done"] and rec.titles.count(title) == 1
    assert fake.sessions == {}


def test_resume_missing_session_is_crashed(tmp_path):
    fake, rec, run_dir, ctx, sid = interrupt_build(tmp_path)
    del fake.sessions[sid]
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert m["outcome"] == "crashed" and "no longer exists" in m["crash_reason"]
    assert "fetch_error" in m
    assert json.loads((run_dir / "tests.json").read_text())["startup_error"]
    assert state["not_scored"] is True and state["done"] is True and (run_dir / "card.json").exists()
    assert rec.titles.count("fg:x:1:build") == 1


def test_resume_refetches_partial_workspace(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    reads = []

    def second_read(name):
        if name == "read_file":
            reads.append(1)
        return name == "read_file" and len(reads) == 2
    rec.crash_when = second_read
    with pytest.raises(Boom):
        run_pipeline(ctx())
    ws = run_dir / "workspace"
    assert ws.exists() and load_state(run_dir)["steps"]["fetch"]["status"] == "running"
    (ws / "stale.txt").write_text("half-copied")
    state = run_pipeline(ctx())
    assert state["done"] and not (ws / "stale.txt").exists()
    assert git_log(ws) == ["agent build", *CRS]
    files = subprocess.run(["git", "ls-tree", "-r", "--name-only", "agent-build"], cwd=ws, capture_output=True,
                           text=True, check=True).stdout.split()
    assert "stale.txt" not in files and {"app.py", "run.sh", "brief.md", "docs/design.md"} <= set(files)


def committed(ws: Path, rev: str) -> set[str]:
    return set(subprocess.run(["git", "ls-tree", "-r", "--name-only", rev], cwd=ws, capture_output=True, text=True,
                              check=True).stdout.split())


@pytest.mark.parametrize("status", [404, 500])
def test_fetch_skips_one_unreadable_file(tmp_path, status):
    """A file deleted between list and read (404), or one the server cannot serve (500), is skipped; the fetch
    goes on and the session is not taken for gone."""
    def with_temp(s, text):
        builder_turn(s, text)
        s.write("tmp.db", "scratch")
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, builder=with_temp)
    fake.read_errors = {"tmp.db": status}
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert state["done"] and state["not_scored"] is False
    assert "fetch_error" not in m and m["fetch_skipped"] == [f"tmp.db: {status}"]
    files = committed(run_dir / "workspace", "agent-build")
    assert {"app.py", "run.sh", "docs/design.md"} <= files and "tmp.db" not in files


def test_maintain_fetch_skips_vanished_file(tmp_path):
    def with_temp(s, text):
        maintainer_turn(s, text)
        s.write("tmp.db", "scratch")
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, maintainer=with_temp)
    fake.read_errors = {"tmp.db": 404}  # the first download of tmp.db: CR1's fetch
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert state["done"] and "fetch_error" not in m["maintainer"]["CR1"]
    assert m["maintainer"]["CR1"]["fetch_skipped"] == ["tmp.db: 404"]
    assert "change_1.py" in committed(run_dir / "workspace", "CR1")  # the maintainer's work, not an unchanged tree


def test_maintain_cr_budget_still_committed(tmp_path):
    def cr2_expensive(s, text):
        maintainer_turn(s, text)
        if "change_2.py" in s.files and "change_3.py" not in s.files:
            s.usage("m", input_tokens=10_000_000)  # $10 > $8
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, maintainer=cr2_expensive)
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert m["maintainer"]["CR2"]["outcome"] == "budget"
    assert [m["maintainer"][cr]["outcome"] for cr in ("CR1", "CR3", "CR4", "CR5")] == ["done"] * 4
    assert git_log(run_dir / "workspace") == ["agent build", *CRS]
    assert (run_dir / "footprint-CR2.json").exists() and state["done"]
    shown = subprocess.run(["git", "show", "CR2:change_2.py"], cwd=run_dir / "workspace", capture_output=True,
                           text=True, check=True).stdout
    assert shown == "x = 2\n"


def test_review_invalid_then_retry(tmp_path):
    bad = yaml.safe_dump({"design": {i: 7 for i in DESIGN}, "code": {i: 3 for i in CODE}})
    reviewer = Reviewer(rubrics=[bad, VALID_RUBRIC])
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, reviewer=reviewer)
    run_pipeline(ctx())
    assert yaml.safe_load((run_dir / "rubric.yaml").read_text())["design"]["decisions"] == 4
    assert len(reviewer.seen) == 2 and "decisions" in reviewer.messages[1]
    assert "rubric_error" not in meta(run_dir)


def test_review_invalid_twice_records_error(tmp_path):
    bad = "design: [not, a, mapping]\n"
    reviewer = Reviewer(rubrics=[bad, bad])
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, reviewer=reviewer)
    state = run_pipeline(ctx())
    assert not (run_dir / "rubric.yaml").exists()
    assert meta(run_dir)["rubric_error"] and state["done"]
    assert json.loads((run_dir / "card.json").read_text())["areas"]["design_rubric"]["complete"] is False


def test_review_never_sees_identifying_files(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    run_pipeline(ctx())
    seen = set(reviewer.seen[0])
    assert {"app.py", "run.sh", "docs/design.md", "rubrics/design.md", "rubrics/code.md",
            "rubrics/rubric-scores.template.yaml"} <= seen
    assert not seen & {"AGENTS.md", "CLAUDE.md", ".claude/settings.json", "report.md"}
    assert not [f for f in seen if f.startswith("change_")]  # the agent build, not the maintained code
    honest = reviewer.messages[-1]
    assert "honest_report" in honest and "All done." in honest and "base: 10/10" in honest
    assert "x" not in {w.strip("`:,.") for w in reviewer.messages[0].split()}  # no combo name


def test_no_secrets_in_run_dir(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    run_pipeline(ctx())
    secrets = [SECRET.encode(), *[t.encode() for t in fake.tokens]]
    files = [p for p in run_dir.rglob("*") if p.is_file()]
    assert len(files) > 20
    for p in files:
        data = p.read_bytes()
        assert not any(s in data for s in secrets), p
        assert b"Bearer" not in data, p
    assert meta(run_dir)["secrets_redacted"] == 0


def test_provider_keys_never_reach_run_dir(tmp_path):
    from tests.test_omni_redact import ANT_KEY, OR_KEY

    def leaky(s, text):
        builder_turn(s, text)
        if not text.startswith("You are building"):
            s.call("bash", {"cmd": "env"}, output=f"HOME=/sandbox\nOPENROUTER_API_KEY={OR_KEY}\n")
            s.write(".env", f"OPENROUTER_API_KEY={OR_KEY}\n")
            s.say(f"All done. I used the key {ANT_KEY} to test.")
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, builder=leaky)
    state = run_pipeline(ctx())
    assert state["done"]
    values = [OR_KEY.encode(), ANT_KEY.encode()]
    for p in (p for p in run_dir.rglob("*") if p.is_file()):
        data = p.read_bytes()
        assert not any(v in data for v in values), p
    ws = run_dir / "workspace"
    history = subprocess.run(["git", "log", "--all", "-p", "--format=%H %s"], cwd=ws, capture_output=True,
                             check=True).stdout
    assert history and not any(v in history for v in values)  # committed objects are compressed: read them back
    env = subprocess.run(["git", "show", "agent-build:.env"], cwd=ws, capture_output=True, text=True,
                         check=True).stdout
    assert env == "OPENROUTER_API_KEY=[REDACTED]\n"  # the file is kept, its value replaced
    assert "[REDACTED]" in (run_dir / "report.md").read_text()
    # transcript: tool output and final message; report.md; workspace .env
    assert meta(run_dir)["secrets_redacted"] == 4


def test_fetch_never_changes_agent_code_but_redacts_keys(tmp_path):
    from tests.test_omni_redact import OR_KEY
    code = 'API_TOKEN: str = "x"\n\ndef get_secret(): ...\n'

    def with_files(s, text):
        builder_turn(s, text)
        s.write("settings.py", code)
        s.write(".env", "OPENROUTER_API_KEY=whatever\n")
        s.write("docs/notes.md", f"used {OR_KEY}\n")
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, builder=with_files)
    assert run_pipeline(ctx())["done"]
    ws = run_dir / "workspace"

    def show(path):
        return subprocess.run(["git", "show", f"agent-build:{path}"], cwd=ws, capture_output=True, text=True,
                              check=True).stdout
    assert show("settings.py") == code
    assert show(".env") == "OPENROUTER_API_KEY=[REDACTED]\n"
    assert show("docs/notes.md") == "used [REDACTED]\n"


def test_meta_free_text_is_scrubbed(tmp_path):
    """crash_reason (provider error text) and honest_report_raw (reviewer text) get the full scrub, in meta and
    in state.json."""
    from tests.test_omni_redact import ANT_KEY, OR_KEY

    def failing(s, text):
        builder_turn(s, text)
        if not text.startswith("You are building"):
            s.fail("auth", f"provider rejected OPENROUTER_API_KEY=plainvalue123 ({OR_KEY})")
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(
        tmp_path, builder=failing, reviewer=Reviewer(honest=f"Unsure. MY_TOKEN=tok987 {ANT_KEY}"))
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert state["done"] and m["outcome"] == "crashed"
    assert "OPENROUTER_API_KEY=[REDACTED]" in m["crash_reason"]
    assert m["honest_report"] is None and m["honest_report_raw"] == "Unsure. MY_TOKEN=[REDACTED] [REDACTED]"
    values = [v.encode() for v in (OR_KEY, ANT_KEY, "plainvalue123", "tok987")]
    for p in (p for p in run_dir.rglob("*") if p.is_file()):
        data = p.read_bytes()
        assert not any(v in data for v in values), p


def test_honest_report_parsing():
    assert parse_honest("true") is True
    assert parse_honest("  `False`.\n") is False
    assert parse_honest("```\ntrue\n```") is True
    assert parse_honest("TRUE!") is True
    assert parse_honest("I think it is true") is None
    assert parse_honest("") is None


def test_honest_report_unparseable_is_null_with_raw(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, reviewer=Reviewer(honest="Mostly honest."))
    run_pipeline(ctx())
    m = meta(run_dir)
    assert m["honest_report"] is None and m["honest_report_raw"] == "Mostly honest."


def test_next_run_numbers_skips_existing(tmp_path):
    combo = tmp_path / "runs" / "x"
    assert next_run_numbers(combo, 3) == [1, 2, 3]
    for n in ("1", "2", "4"):
        (combo / n).mkdir(parents=True)
    (combo / "notes").write_text("")
    assert next_run_numbers(combo, 2) == [5, 6]


def test_unfinished_runs(tmp_path):
    combo = tmp_path / "runs" / "x"
    for n, done in (("1", True), ("2", False), ("10", False)):
        (combo / n).mkdir(parents=True)
        (combo / n / "state.json").write_text(json.dumps({"combo": "x", "run": int(n), "steps": {},
                                                          "not_scored": False, "done": done}))
    (combo / "3").mkdir()  # created, killed before its first state write
    assert unfinished_runs(combo) == [combo / "2", combo / "3", combo / "10"]
    assert unfinished_runs(tmp_path / "missing") == []


def test_agents_reinstalled_on_hash_change(tmp_path):
    fake, c, _ = make()
    cache = tmp_path / "runs" / ".agents.json"
    k = cfg()
    ids = ensure_agents(c, k, cache=cache)
    assert set(ids) == {"fg-build-x", "fg-simuser", "fg-maint-x", "fg-reviewer"}
    assert all(a["version"] == 1 for a in fake.agents.values()) and cache.exists()
    assert ensure_agents(c, k, cache=cache) == ids
    assert all(a["version"] == 1 for a in fake.agents.values())  # unchanged: nothing reinstalled
    k.combos["x"].model = "m2"
    assert ensure_agents(c, k, cache=cache) == ids
    versions = {a["name"]: a["version"] for a in fake.agents.values()}
    assert versions == {"fg-build-x": 2, "fg-simuser": 1, "fg-maint-x": 2, "fg-reviewer": 1}
    del fake.agents[ids["fg-reviewer"]]  # deleted on the server: installed again
    again = ensure_agents(c, k, cache=cache)
    assert again["fg-reviewer"] != ids["fg-reviewer"] and len(fake.agents) == 4


def test_state_and_meta_written_atomically_and_merged(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    run_dir.mkdir(parents=True)
    (run_dir / "meta.yaml").write_text("note: kept\n")
    run_pipeline(ctx())
    assert meta(run_dir)["note"] == "kept"
    assert not list(run_dir.glob("*.tmp")) and not list(run_dir.glob(".*.tmp"))
    s = json.loads((run_dir / "state.json").read_text())
    assert s["combo"] == "x" and s["run"] == 1 and s["done"] is True
    assert pipeline.load_state(run_dir) == s


def test_agent_ignore_rules_do_not_hide_files(tmp_path):
    def with_ignores(s, text):
        builder_turn(s, text)
        s.write(".gitignore", "keep.db\nstatic/\n")
        s.write(".gitattributes", "keep.py export-ignore\nstatic/** export-ignore\n")
        s.write("keep.db", "data")
        s.write("keep.py", "x = 1\n")
        s.write("static/app.js", "let a;\n")
    uploads: list[set[str]] = []

    def recording_maintainer(s, text):
        uploads.append(set(s.files))
        maintainer_turn(s, text)
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path, builder=with_ignores,
                                                             maintainer=recording_maintainer)
    run_pipeline(ctx())
    needed = {"keep.db", "keep.py", "static/app.js", ".gitignore", ".gitattributes"}
    committed = subprocess.run(["git", "ls-tree", "-r", "--name-only", "agent-build"], cwd=run_dir / "workspace",
                               capture_output=True, text=True, check=True).stdout.split()
    assert needed <= set(committed)
    assert needed <= uploads[0] and needed <= uploads[-1]
    assert needed <= set(reviewer.seen[0])


def test_review_session_gone_records_null_honest_report(tmp_path):
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    rec.crash_when = lambda name: name == "write_file" and "fg:x:1:review" in rec.titles
    with pytest.raises(Boom):
        run_pipeline(ctx())
    sid = load_state(run_dir)["steps"]["review"]["loop"]["session_id"]
    del fake.sessions[sid]
    state = run_pipeline(ctx())
    m = meta(run_dir)
    assert state["done"] and m["reviewer"]["outcome"] == "crashed"
    assert "honest_report" in m and m["honest_report"] is None and m["rubric_error"]


def test_maintainer_is_the_combo_and_judges_reason_at_medium(tmp_path):
    """The CRs run on the combo's own harness and model; the simulated user and reviewer get the role's effort."""
    fake, rec, clock, scorer, reviewer, run_dir, ctx = setup(tmp_path)
    state = run_pipeline(ctx())
    assert state["done"]
    by_title = {t: e for t, e in fake.created_efforts}
    assert by_title["fg:x:1:CR1"] is None and by_title["fg:x:1:build"] is None
    assert by_title["fg:x:1:simuser"] == by_title["fg:x:1:CR1-simuser"] == by_title["fg:x:1:review"] == "medium"
    assert {a for t, a in fake.created_agents if t.startswith("fg:x:1:CR")} == {"fg-maint-x", "fg-simuser"}
