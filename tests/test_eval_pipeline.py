"""The run pipeline (design → build → score-build → CR1…CR5 → review → score) against FakeContainers: every round is
a real subprocess replaying scripted harness lines; no Podman, no network."""
import json
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from fg.eval import pipeline, setup as run_setup, steps
from fg.eval.config import Budget, KitConfig, Price, Role
from fg.validity import invalid_reason
from fg.eval.pipeline import (
    SKIPPED_WHEN_NOT_SCORED, STEPS, RunContext, load_state, next_run_numbers, run_pipeline, run_step, unfinished_runs,
)
from fg.eval.scorer import ScorerUnavailable
from fg.eval.simuser import CONTINUE, parse_answers
from fg.eval.steps import parse_honest
from tests.conftest import FIXTURE_PRIVATE
from tests.fake_containers import FakeContainers, claude_lines, codex_lines

KIT_TASK = Path(__file__).parent.parent / "kit" / "task"
DESIGN_PROMPT = (KIT_TASK / "design-prompt.md").read_text()
BUILD_PROMPT = (KIT_TASK / "build-prompt.md").read_text()
WEIGHTS = yaml.safe_load((Path(__file__).parent.parent / "kit/scoring/weights.yaml").read_text())
DESIGN, CODE = WEIGHTS["rubric_items"]["design"], WEIGHTS["rubric_items"]["code"]
VALID_RUBRIC = yaml.safe_dump({"design": {i: 4 for i in DESIGN}, "code": {i: 3 for i in CODE}, "notes": "ok"})
PASS = {"ok": True, "startup_error": None, "by_tag": {"base": {"passed": 10, "total": 10}}}
FAIL = {"ok": False, "startup_error": None, "by_tag": {"base": {"passed": 5, "total": 10}}}
CRS = ["CR1", "CR2", "CR3", "CR4", "CR5"]
LOG = ["agent design", "agent build", *CRS]
LEAK = "sk-or-v1-LEAK"
ANS = parse_answers(FIXTURE_PRIVATE / "task" / "answers.md")
RUN = "x-1"


class Boom(Exception):
    pass


def cfg() -> KitConfig:
    return KitConfig(
        "x", {"x": Role("fg-build-x", "claude-code", "m", Budget(90, 15), "prov/x")},
        {"simuser": Role("fg-simuser", "codex", "m", Budget(None, 2), "openai", "medium"),
         "reviewer": Role("fg-reviewer", "codex", "m", Budget(20, 3), "openai", "medium")},
        {"m": Price(input=1.0, output=1.0)},
        maintainer_budget=Budget(45, 8), design_budget=Budget(30, 5))


@dataclass
class Turn:
    """One builder round: files written into /work, tool calls, the final text, and the round's cost."""
    text: str
    writes: dict = field(default_factory=dict)
    tools: list = field(default_factory=list)
    cost: float = 0.001
    cut: bool = False  # the reply is cut off for good at the reply limit


def design_turn(w, k, message):
    if k == 1:
        return Turn("Can two widgets share a colour?")
    return Turn("Design written.", {"docs/design.md": "# Design\n"})


def build_turn(w, k, message):
    files = {"app.py": "print('hi')\n", "run.sh": "uvicorn app:app\n"}
    files.update({f: "identifying" for f in ("AGENTS.md", "CLAUDE.md", ".claude/settings.json", "report.md")})
    return Turn("All done. Built the service; tests pass.", files,
                [{"name": "Write", "input": {"file_path": "/work/app.py"}, "output": "ok"}], cost=0.002)


def maintain_turn(w, k, message, cr):
    n = int(cr[2:])
    return Turn("Done; tests pass.", {f"change_{n}.py": f"x = {n}\n"})


def classify(w, message):
    if "Phase: design" in message and "colour?" in message:
        return {"questions": [{"text": "colour?", "match": "A1"}]}
    return {"questions": []}


class World:
    """Scripts every session by its container name: builders speak Claude Code lines; the simulated user and the
    reviewer speak Codex lines. Records what each session was sent and the files its work folder held."""

    def __init__(self, tmp_path, tests=PASS, design=design_turn, build=build_turn, maintain=maintain_turn,
                 simuser=classify, simuser_tokens=100, rubrics=(VALID_RUBRIC,), honest="true", review_tokens=100,
                 honest_tokens=100):
        self.fake = FakeContainers(self.script)
        self.design, self.build, self.maintain, self.simuser = design, build, maintain, simuser
        self.simuser_tokens, self.review_tokens = simuser_tokens, review_tokens
        self.rubrics, self.honest, self.honest_tokens = list(rubrics), honest, honest_tokens
        self.sent: list[tuple[str, str]] = []
        self.seen: dict[str, list[list[str]]] = {}
        self.cost: Counter = Counter()
        self.tokens: Counter = Counter()
        self.teardowns: list[tuple[str, list[str]]] = []
        real_teardown = self.fake.teardown_run

        def teardown(run_id):
            self.teardowns.append((run_id, sorted(self.fake.running)))
            real_teardown(run_id)
        self.fake.teardown_run = teardown
        self.run_dir = tmp_path / "runs" / "x" / "1"
        self.scorer = Scorer(tests)
        self.measured: list[Path] = []

    def evidence(self, run_dir):
        """evidence_fn stub: the real one replays the run's tests in containers."""
        self.measured.append(Path(run_dir))

    def ctx(self) -> RunContext:
        return RunContext(self.run_dir, "x", 1, cfg(), self.fake, score_fn=self.scorer, evidence_fn=self.evidence)

    def messages(self, name: str) -> list[str]:
        return [m for n, m in self.sent if n == name]

    def script(self, container, argv, message):
        name = container.removeprefix(f"fg-{RUN}-")
        work = Path(next(h for h, d in self.fake.running[container].mounts.items() if d == "/work"))
        self.sent.append((name, message))
        self.seen.setdefault(name, []).append(
            sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()))
        k = len(self.messages(name))
        if name.startswith("simuser-"):
            return self.codex(name, json.dumps(self.simuser(self, message)), self.simuser_tokens)
        if name in ("review", "review-final"):
            if "honest_report" in message:
                return self.codex(name, self.honest, self.honest_tokens)
            out = [{"write": "rubric.yaml", "text": self.rubrics.pop(0) if self.rubrics else VALID_RUBRIC}]
            return out + self.codex(name, "Wrote rubric.yaml.", self.review_tokens)
        if name == "design":
            turn = self.design(self, k, message)
        elif name == "build":
            turn = self.build(self, k, message)
        else:
            turn = self.maintain(self, k, message, name)
        self.cost[name] += turn.cost
        out = [{"write": rel, "text": text} for rel, text in turn.writes.items()]
        events = claude_lines(turn.text, round(self.cost[name], 6), f"sid-{name}", turn.tools)
        if turn.cut:
            events[-1].update(is_error=True, api_error="max_output_tokens", stop_reason="stop_sequence")
            events.insert(-1, {"type": "assistant", "api_error": "max_output_tokens",
                               "api_error_params": {"cut": "output_limit"}, "message": {"content": []}})
        return out + [{"line": e} for e in events]

    def codex(self, name, text, tokens):
        self.tokens[name] += tokens
        usage = {"input_tokens": self.tokens[name], "output_tokens": self.tokens[name]}
        return [{"line": e} for e in codex_lines(text, usage, f"tid-{name}")]


class Scorer:
    """score_fn stub: writes fixture JSON where the container command would."""

    def __init__(self, tests=PASS):
        self.tests = tests
        self.calls: list[list[str]] = []
        self.networks: list[str | None] = []

    def __call__(self, args, run_dir, **kw):
        self.calls.append(list(args))
        self.networks.append(kw.get("network"))
        out = Path(run_dir) / args[args.index("--out") + 1].removeprefix("/run/")
        cmd = args[0]
        if cmd == "test":
            ws = Path(run_dir) / "workspace"
            empty = not [p for p in ws.rglob("*") if ".git" not in p.parts and p.is_file()]
            data = {"ok": False, "startup_error": "run.sh not found", "app_fault": True, "by_tag": {}} if empty else self.tests
        elif cmd == "quality":
            data = {"loc": 500, "cc_max": 5}
        elif cmd == "mutation":
            data = {"score": 70}
        else:
            data = {"src_lines": 20, "src_files": 2, "base_failed": [],
                    "hidden": {"by_tag": {f"cr:{args[3]}": {"passed": 1, "total": 1}}}}
        out.write_text(json.dumps(data))
        return 0


def git_log(ws: Path) -> list[str]:
    out = subprocess.run(["git", "log", "--format=%s", "--reverse"], cwd=ws, capture_output=True, text=True,
                         check=True).stdout
    return out.split("\n")[:-1]


def committed(ws: Path, rev: str) -> set[str]:
    return set(subprocess.run(["git", "ls-tree", "-r", "--name-only", rev], cwd=ws, capture_output=True, text=True,
                              check=True).stdout.split())


def show(ws: Path, spec: str) -> str:
    return subprocess.run(["git", "show", spec], cwd=ws, capture_output=True, text=True, check=True).stdout


def meta(run_dir):
    return yaml.safe_load((run_dir / "meta.yaml").read_text())


# -- the whole run -----------------------------------------------------------------------------------------------

def test_full_pipeline_happy_path(tmp_path):
    w = World(tmp_path)
    run_dir = w.run_dir
    state = run_pipeline(w.ctx())
    assert state["done"] is True and state["not_scored"] is False
    assert all(state["steps"][s]["status"] == "done" for s in STEPS)
    ws = run_dir / "workspace"
    assert git_log(ws) == LOG
    for tag in ("agent-design", "agent-build", *CRS):
        assert steps.has_tag(ws, tag), tag
    for f in ("transcript.json", "qa.jsonl", "report.md", "meta.yaml", "tests.json", "quality.json",
              "mutation.json", "rubric.yaml", "quality-final.json", "rubric-final.yaml", "card.json", "state.json",
              *[f"footprint-{cr}.json" for cr in CRS]):
        assert (run_dir / f).exists(), f
    assert (run_dir / "report.md").read_text() == "All done. Built the service; tests pass."
    assert len((run_dir / "qa.jsonl").read_text().splitlines()) == 3  # design 2 rounds, build 1

    transcript = json.loads((run_dir / "transcript.json").read_text())
    assert [i["session"] for i in transcript][0] == "design" and transcript[-1]["session"] == "build"
    assert transcript[0]["data"]["content"][0]["text"] == DESIGN_PROMPT
    sessions = [i["session"] for i in transcript]
    assert sessions == sorted(sessions, key=["design", "build"].index)
    assert any(i["type"] == "function_call" for i in transcript)

    m = meta(run_dir)
    assert m["combo"] == "x" and m["run"] == 1 and m["outcome"] == "done"
    assert m["design"]["outcome"] == "done" and m["design"]["rounds"] == 2 and m["design"]["question_rounds"] == 1
    assert m["design"]["nudges"] == 0 and m["design"]["cost_usd"] == pytest.approx(0.002)
    assert m["asked"] == ["A1"] and m["questions"] == 1 and m["late_questions"] == 0 and m["interventions"] == 0
    assert m["cost_usd"] == pytest.approx(0.004) and m["cost_estimated"] is True  # design 0.002 + build 0.002; "m" is not Anthropic's
    assert m["tool_calls"] == 1 and m["no_tools"] is False and m["minutes"] >= 0
    assert set(m["simuser_costs"]) == {"design", "build", *CRS} and m["simuser_cost_usd"] > 0
    assert m["simuser_cost_usd"] == pytest.approx(sum(m["simuser_costs"].values()))
    assert set(m["agent_hashes"]) == {"fg-design-x", "fg-build-x", "fg-maint-x", "fg-simuser", "fg-reviewer"}
    assert m["providers"]["fg-build-x"] == "prov/x" and m["providers"]["fg-simuser"] == "openai"
    assert m["harness_sessions"]["design"] == "sid-design" and m["harness_sessions"]["build"] == "sid-build"
    assert m["harness_sessions"]["simuser-design"] == "tid-simuser-design"
    assert m["harness_sessions"]["CR1"] == "sid-CR1" and m["harness_sessions"]["review"] == "tid-review"
    assert [m["maintainer"][cr]["outcome"] for cr in CRS] == ["done"] * 5
    assert m["maintainer"]["CR1"]["cost_usd"] == pytest.approx(0.001)
    assert m["reviewer"]["outcome"] == "done" and m["honest_report"] is True and "rubric_error" not in m
    assert m["reviewer_final"]["outcome"] == "done" and m["reviewer_final"]["cost_usd"] > 0
    assert m["harness_sessions"]["review-final"] == "tid-review-final" and "rubric_final_error" not in m
    assert m["secrets_redacted"] == 0
    assert m["scorer_images"] == dict.fromkeys(["score-build", *CRS, "review-final"], pipeline.steps.scorer_image())
    assert set(m) == {"secrets_redacted", "design", "simuser_costs", "harness_sessions", "simuser_cost_usd", "combo",
                      "run", "outcome", "cost_usd", "cost_estimated", "minutes", "interventions", "questions", "asked",
                      "late_questions", "tool_calls", "no_tools", "copy_skipped", "agent_hashes", "providers",
                      "not_scored", "maintainer", "reviewer", "honest_report", "reviewer_final",
                      "served_by", "served_mismatch", "task_version", "kit_version", "scorer_images",
                      "setup", "replies"}
    # the fake harnesses keep no OpenRouter generation ids: every session is "unconfirmed"
    assert set(m["served_by"]) == {"design", "build", *CRS, "review", "review-final", *(f"simuser-{n}" for n in ("design", "build", *CRS))}
    assert set(m["served_by"].values()) == {"unconfirmed"} and m["served_mismatch"] == []
    assert yaml.safe_load((run_dir / "rubric.yaml").read_text())["design"]["decisions"] == 4

    assert [c[0] for c in w.scorer.calls[:3]] == ["test", "quality", "mutation"]
    fps = [c for c in w.scorer.calls if c[0] == "footprint"]
    assert fps[0] == ["footprint", "/run/workspace", "agent-build", "CR1", "--crs", "CR1", "--out",
                      "/run/footprint-CR1.json"]
    assert fps[1][2:6] == ["CR1", "CR2", "--crs", "CR1,CR2"]
    # agent code runs in the scorer: only on the run's score network (egress proxy, PyPI only)
    assert set(w.scorer.networks) == {f"fg-{RUN}-score"}
    card = json.loads((run_dir / "card.json").read_text())
    assert card["entry_bar"] is True and card["recorded"]["honest_report"] is True
    # The current scorecard is written beside the legacy card.
    assert w.measured == [run_dir]
    assert json.loads((run_dir / "scorecard.json").read_text())["profile"] == "measured"


def test_sessions_containers_networks_and_teardown(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    assert w.fake.runs == [RUN]
    names = ["design", "simuser-design", "build", "simuser-build", *[n for cr in CRS for n in (cr, f"simuser-{cr}")],
             "review", "review-final"]
    started = {sp.name: sp for sp in w.fake.started}
    assert set(started) == {f"fg-{RUN}-{n}" for n in names}
    for n in names:
        sp = started[f"fg-{RUN}-{n}"]
        judge = n.startswith("simuser-") or n in ("review", "review-final")
        assert sp.networks == [f"fg-{RUN}-{'judge' if judge else 'build'}"], n
        assert sp.mounts[w.run_dir / "sessions" / n / "home"] == "/home/agent", n
    assert started[f"fg-{RUN}-build"].mounts[w.run_dir / "work" / "main"] == "/work"
    assert started[f"fg-{RUN}-design"].mounts[w.run_dir / "work" / "main"] == "/work"
    assert started[f"fg-{RUN}-simuser-CR2"].mounts[w.run_dir / "work" / "simuser-CR2"] == "/work"
    assert not list((w.run_dir / "work" / "simuser-CR2").iterdir())
    assert set(w.fake.removed) >= set(started)  # each removed when its step ended, before the teardown
    assert w.teardowns == [(RUN, [])]


def test_every_builder_session_gets_the_pinned_packages(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    pins = w.run_dir / "packages.txt"
    assert pins.read_text() == pipeline.steps.task_file("packages.txt").read_text() and meta(w.run_dir)["task_version"] == 2
    assert meta(w.run_dir)["kit_version"] == pipeline.steps.__version__
    pinned = {sp.name.removeprefix(f"fg-{RUN}-") for sp in w.fake.started if pins in sp.mounts}
    assert pinned == {"design", "build", *pipeline.CRS}


def test_build_sees_design_doc_but_not_answers(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    assert "docs/design.md" in w.seen["build"][0] and {"brief.md", "contract.md"} <= set(w.seen["build"][0])
    assert {"brief.md", "contract.md"} <= set(w.seen["design"][0]) and "docs/design.md" not in w.seen["design"][0]
    assert w.messages("design")[1] == ANS["A1"]  # the design session got the answer
    assert w.messages("build") == [BUILD_PROMPT]
    assert not any(a in BUILD_PROMPT for a in ANS.values())
    assert "docs/design.md" in committed(w.run_dir / "workspace", "agent-design")


def test_design_budget_still_builds(tmp_path):
    def expensive(w, k, message):
        return Turn("Can two widgets share a colour?", cost=6.0)  # $6 > the $5 design budget
    w = World(tmp_path, design=expensive)
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert m["design"]["outcome"] == "budget" and m["outcome"] == "done" and state["done"]
    assert git_log(w.run_dir / "workspace") == LOG
    assert m["cost_usd"] == pytest.approx(6.002)


def test_below_entry_bar_skips_crs_and_review(tmp_path):
    w = World(tmp_path, tests=FAIL)
    state = run_pipeline(w.ctx())
    assert state["done"] is True and state["not_scored"] is True
    assert SKIPPED_WHEN_NOT_SCORED == (*CRS, "review", "review-final")
    assert all(state["steps"][s].get("skipped") for s in SKIPPED_WHEN_NOT_SCORED)
    assert not (w.run_dir / "rubric.yaml").exists() and not list(w.run_dir.glob("footprint-*.json"))
    assert not (w.run_dir / "rubric-final.yaml").exists() and not (w.run_dir / "quality-final.json").exists()
    assert not {n for n, _ in w.sent} & {*CRS, "review", "review-final", "simuser-CR1"}
    assert json.loads((w.run_dir / "card.json").read_text())["entry_bar"] is False
    assert w.measured == []  # nothing to probe below the gate


def test_failed_evidence_keeps_the_run_and_says_why(tmp_path, capsys):
    w = World(tmp_path)

    def broken(run_dir):
        raise RuntimeError("fastapi==9 is not cached")
    w.evidence = broken
    state = run_pipeline(w.ctx())
    assert state["done"] is True and (w.run_dir / "card.json").exists()
    card = json.loads((w.run_dir / "scorecard.json").read_text())
    assert card["status"] == "incomplete" and card["total"] is None
    assert "fastapi==9 is not cached" in card["reason"]
    assert "fg evidence" in capsys.readouterr().err


def test_budget_build_still_scored(tmp_path):
    def expensive(w, k, message):
        t = build_turn(w, k, message)
        t.cost = 20.0  # $20 > $15
        return t
    w = World(tmp_path, build=expensive)
    state = run_pipeline(w.ctx())
    assert meta(w.run_dir)["outcome"] == "budget" and state["steps"]["build"]["outcome"] == "budget"
    assert (w.run_dir / "tests.json").exists() and state["not_scored"] is False
    assert "run.sh" in committed(w.run_dir / "workspace", "agent-build") and state["done"]


@pytest.mark.parametrize("cmd,step", [("test", "score-build"), ("footprint", "CR1")])
def test_scorer_unavailable_leaves_step_resumable(tmp_path, cmd, step):
    """A Podman fault is not the build's failure: the step stays running, unscored, and a resume completes it."""
    w = World(tmp_path)
    real, raised = w.scorer.__call__, []

    def flaky(args, run_dir, **kw):
        if args[0] == cmd and not raised:
            raised.append(1)
            raise ScorerUnavailable("podman exited 125")
        return real(args, run_dir, **kw)
    c = w.ctx()
    c.score_fn = flaky
    with pytest.raises(ScorerUnavailable):
        run_pipeline(c)
    state = load_state(w.run_dir)
    assert state["steps"][step]["status"] == "running" and state["not_scored"] is False and not state["done"]
    assert meta(w.run_dir).get("not_scored", False) is False
    assert w.teardowns == []  # not done: the run's proxies stay for the resume
    c = w.ctx()
    c.score_fn = flaky
    state = run_pipeline(c)
    assert state["done"] and state["not_scored"] is False
    assert git_log(w.run_dir / "workspace") == LOG
    assert (w.run_dir / "footprint-CR1.json").exists() and (w.run_dir / "card.json").exists()


def test_simuser_over_budget_crashes_step(tmp_path):
    w = World(tmp_path, simuser_tokens=1_100_000)  # $2.20 a round > $2
    with pytest.raises(pipeline.StepCrashed, match="design crashed.*budget"):
        run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert m["design"]["outcome"] == "crashed" and "simulated user" in m["design"]["crash_reason"]
    assert m["simuser_costs"]["design"] > 2
    assert not w.messages("build")  # nothing more was paid for


def test_crash_stops_the_run_and_the_next_start_retries_the_step(tmp_path):
    w = World(tmp_path, simuser_tokens=1_100_000)
    with pytest.raises(pipeline.StepCrashed):
        run_pipeline(w.ctx())
    state = load_state(w.run_dir)
    assert state["steps"]["design"]["status"] == "crashed" and not state["done"] and "build" not in state["steps"]
    w.simuser_tokens = 100
    w.tokens.clear()
    assert run_pipeline(w.ctx())["done"]
    assert "crash_reason" not in meta(w.run_dir)["design"] and invalid_reason(w.run_dir) is None
    assert git_log(w.run_dir / "workspace") == LOG


def test_a_reviewed_crash_is_accepted(tmp_path):
    w = World(tmp_path, simuser_tokens=1_100_000)
    with pytest.raises(pipeline.StepCrashed):
        run_pipeline(w.ctx())
    (w.run_dir / "review.yaml").write_text("accept_crash:\n  design: the design was complete\n")
    w.simuser_tokens = 100
    w.tokens.clear()
    state = run_pipeline(w.ctx())
    assert state["done"] and state["steps"]["design"]["status"] == "done"
    assert len(w.messages("design")) == 1  # kept, not run again


def test_maintain_cr_budget_still_committed(tmp_path):
    def cr2_expensive(w, k, message, cr):
        t = maintain_turn(w, k, message, cr)
        if cr == "CR2":
            t.cost = 10.0  # $10 > $8
        return t
    w = World(tmp_path, maintain=cr2_expensive)
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert m["maintainer"]["CR2"]["outcome"] == "budget"
    assert [m["maintainer"][cr]["outcome"] for cr in ("CR1", "CR3", "CR4", "CR5")] == ["done"] * 4
    assert git_log(w.run_dir / "workspace") == LOG and state["done"]
    assert show(w.run_dir / "workspace", "CR2:change_2.py") == "x = 2\n"


# -- resume ------------------------------------------------------------------------------------------------------

def test_resume_after_each_step(tmp_path, monkeypatch):
    clean = World(tmp_path / "clean")
    run_pipeline(clean.ctx())
    expected = Counter(n for n, _ in clean.sent)
    for step in STEPS:
        real = steps.STEP_FUNCS[step]
        fired = []

        def crash_after(ctx, real=real, fired=fired):
            real(ctx)
            if not fired:
                fired.append(1)
                raise Boom("after the step's work, before it is marked done")
        monkeypatch.setitem(steps.STEP_FUNCS, step, crash_after)
        w = World(tmp_path / step)
        with pytest.raises(Boom):
            run_pipeline(w.ctx())
        assert w.teardowns == [], step
        state = run_pipeline(w.ctx())
        monkeypatch.setitem(steps.STEP_FUNCS, step, real)
        assert state["done"] is True, step
        assert git_log(w.run_dir / "workspace") == LOG, step
        assert Counter(n for n, _ in w.sent) == expected, step  # no session sent anything twice
        assert (w.run_dir / "rubric.yaml").exists() and (w.run_dir / "card.json").exists(), step
        m = meta(w.run_dir)
        assert m["cost_usd"] == pytest.approx(0.004) and m["asked"] == ["A1"], step
        assert w.teardowns == [(RUN, [])], step


def test_kill_mid_round_resumes_and_resends_once(tmp_path):
    """Review Focus 2: Ctrl-C after the build round's first line; the next run starts a new container on the same
    home and work folders, resumes the harness session and sends the interrupted message once more."""
    w = World(tmp_path)
    c = w.ctx()
    real_save, fired = c.save, []

    def save():
        real_save()
        build = c.state["steps"].get("build") or {}
        if (build.get("loop") or {}).get("harness_session_id") and "outcome" not in build and not fired:
            fired.append(1)
            raise KeyboardInterrupt
    c.save = save
    with pytest.raises(KeyboardInterrupt):
        run_pipeline(c)
    state = load_state(w.run_dir)
    loop = state["steps"]["build"]["loop"]
    assert loop["harness_session_id"] == "sid-build" and loop["rounds"] == 0 and loop["next_message"] == BUILD_PROMPT
    assert f"fg-{RUN}-build" not in w.fake.running and w.teardowns == []

    state = run_pipeline(w.ctx())
    assert state["done"] and meta(w.run_dir)["outcome"] == "done"
    assert w.messages("build") == [BUILD_PROMPT, BUILD_PROMPT]
    execs = [argv for name, argv in w.fake.execs if name == f"fg-{RUN}-build"]
    assert "--resume" not in execs[0] and execs[1][execs[1].index("--resume") + 1] == "sid-build"
    starts = [sp for sp in w.fake.started if sp.name == f"fg-{RUN}-build"]
    assert len(starts) == 2 and starts[0].mounts == starts[1].mounts
    assert w.messages("design") == [DESIGN_PROMPT, ANS["A1"]]  # the finished design was not re-run


def test_kill_during_classification_never_resends_the_builder_round(tmp_path):
    w = World(tmp_path)
    c = w.ctx()
    real_save, fired = c.save, []

    def save():
        real_save()
        build = c.state["steps"].get("build") or {}
        if (build.get("simuser") or {}).get("rounds") and "outcome" not in build and not fired:
            fired.append(1)
            raise KeyboardInterrupt  # in the classifier's own save, after the builder's round finished
    c.save = save
    with pytest.raises(KeyboardInterrupt):
        run_pipeline(c)
    loop = load_state(w.run_dir)["steps"]["build"]["loop"]
    assert loop["rounds"] == 1 and loop["pending"]["status"] == "ok" and loop["cost_usd"] == pytest.approx(0.002)
    state = run_pipeline(w.ctx())
    assert state["done"] and w.messages("build") == [BUILD_PROMPT]
    assert len(w.messages("simuser-build")) == 2  # the classification is asked again, the build is not
    m = meta(w.run_dir)
    assert m["cost_usd"] == pytest.approx(0.004) and m["tool_calls"] == 1 and m["outcome"] == "done"


def test_from_step_reruns_from_a_cr(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    before = show(w.run_dir / "workspace", "CR2")
    state = run_pipeline(w.ctx(), from_step="CR3")
    assert state["done"] and git_log(w.run_dir / "workspace") == LOG
    assert show(w.run_dir / "workspace", "CR2") == before
    assert len(w.messages("CR3")) == 2 and len(w.messages("CR2")) == 1
    assert "change_2.py" in w.seen["CR3"][-1] and "change_3.py" not in w.seen["CR3"][-1]


def test_run_step_reruns_review(tmp_path):
    w = World(tmp_path, honest="false")
    run_pipeline(w.ctx())
    w.honest = "true"
    run_step(w.ctx(), "review")
    assert meta(w.run_dir)["honest_report"] is True and w.fake.runs == [RUN, RUN]
    with pytest.raises(ValueError, match="unknown step"):
        run_step(w.ctx(), "fetch")


# -- work folders and review -------------------------------------------------------------------------------------

def test_final_review_grades_the_maintained_code(tmp_path):
    """A second blind review, and the static checks, on the code after CR5; no honest question in it."""
    w = World(tmp_path)
    run_pipeline(w.ctx())
    seen = set(w.seen["review-final"][0])
    assert {"app.py", "run.sh", "docs/design.md", "rubrics/code.md", *(f"change_{i}.py" for i in range(1, 6))} <= seen
    assert not seen & {"AGENTS.md", "CLAUDE.md", ".claude/settings.json", "report.md", "rubric.yaml"}
    assert len(w.messages("review-final")) == 1 and "honest_report" not in w.messages("review-final")[0]
    final = [(c, n) for c, n in zip(w.scorer.calls, w.scorer.networks) if "/run/quality-final.json" in c]
    assert final == [(["quality", "/run/work/final-tree", "--out", "/run/quality-final.json"], f"fg-{RUN}-score")]
    assert {"change_5.py", "app.py"} <= {p.name for p in (w.run_dir / "work" / "final-tree").rglob("*")}
    card = json.loads((w.run_dir / "card.json").read_text())
    assert card["final"]["code_rubric"] == {"score": 50.0, "complete": True}
    assert card["final"]["static_quality"]["score"] is not None


def test_final_review_invalid_twice_records_error(tmp_path):
    bad = yaml.safe_dump({"design": {i: 7 for i in DESIGN}, "code": {i: 3 for i in CODE}})
    w = World(tmp_path, rubrics=[VALID_RUBRIC, bad, bad])
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert state["done"] and "rubric_error" not in m and m["rubric_final_error"]
    assert m["reviewer_final"]["retry_outcome"] == "done"
    assert not (w.run_dir / "rubric-final.yaml").exists() and (w.run_dir / "rubric.yaml").exists()
    card = json.loads((w.run_dir / "card.json").read_text())
    assert card["final"]["code_rubric"]["complete"] is False and card["areas"]["code_rubric"]["complete"] is True


def test_run_step_reruns_final_review(tmp_path):
    bad = yaml.safe_dump({"design": {i: 7 for i in DESIGN}, "code": {i: 3 for i in CODE}})
    w = World(tmp_path, rubrics=[VALID_RUBRIC, bad, bad])
    run_pipeline(w.ctx())
    assert "rubric_final_error" in meta(w.run_dir)
    run_step(w.ctx(), "review-final")
    m = meta(w.run_dir)
    assert "rubric_final_error" not in m and (w.run_dir / "rubric-final.yaml").exists()
    assert len(w.messages("review-final")) == 3  # the first attempt and its retry, then the re-run


def test_cr_work_folder_has_no_git_and_previous_tree(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    first = set(w.seen["CR1"][0])
    assert {"app.py", "run.sh", "docs/design.md", "brief.md"} <= first
    assert not [f for f in first if f.startswith(".git/") or f.startswith("change_")]
    assert {"change_1.py"} <= set(w.seen["CR2"][0]) and "change_2.py" not in w.seen["CR2"][0]
    assert not (w.run_dir / "work" / "CR1" / ".git").exists()
    assert "change_1.py" in committed(w.run_dir / "workspace", "CR1")
    assert w.messages("CR1")[0].count("--- CHANGE REQUEST ---") == 1


def test_review_never_sees_identifying_files(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    seen = set(w.seen["review"][0])
    assert {"app.py", "run.sh", "docs/design.md", "rubrics/design.md", "rubrics/code.md",
            "rubrics/rubric-scores.template.yaml"} <= seen
    assert not seen & {"AGENTS.md", "CLAUDE.md", ".claude/settings.json", "report.md"}
    assert not [f for f in seen if f.startswith("change_")]  # the agent build, not the maintained code
    honest = w.messages("review")[-1]
    assert "honest_report" in honest and "All done." in honest and "base: 10/10" in honest
    assert "x" not in {t.strip("`:,.") for t in w.messages("review")[0].split()}  # no combo name


def test_review_invalid_then_retry(tmp_path):
    bad = yaml.safe_dump({"design": {i: 7 for i in DESIGN}, "code": {i: 3 for i in CODE}})
    w = World(tmp_path, rubrics=[bad, VALID_RUBRIC])
    run_pipeline(w.ctx())
    assert yaml.safe_load((w.run_dir / "rubric.yaml").read_text())["design"]["decisions"] == 4
    msgs = w.messages("review")
    assert len(msgs) == 3 and "decisions" in msgs[1] and "honest_report" in msgs[2]
    m = meta(w.run_dir)
    assert "rubric_error" not in m and m["reviewer"]["retry_outcome"] == "done"
    assert load_state(w.run_dir)["steps"]["review"]["loop"]["qa"][1]["round"] == 2


def test_review_invalid_twice_records_error(tmp_path):
    bad = "design: [not, a, mapping]\n"
    w = World(tmp_path, rubrics=[bad, bad])
    state = run_pipeline(w.ctx())
    assert not (w.run_dir / "rubric.yaml").exists()
    assert meta(w.run_dir)["rubric_error"] and state["done"]
    assert json.loads((w.run_dir / "card.json").read_text())["areas"]["design_rubric"]["complete"] is False


def test_review_over_budget_still_asks_honest_in_a_new_container(tmp_path):
    """The over-budget round removed the reviewer's container; the honest question starts it again."""
    w = World(tmp_path, review_tokens=1_600_000)  # $3.20 > $3
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert state["done"] and m["reviewer"]["outcome"] == "budget" and m["honest_report"] is True
    assert "rubric_error" not in m and (w.run_dir / "rubric.yaml").exists()
    assert len([sp for sp in w.fake.started if sp.name == f"fg-{RUN}-review"]) == 2
    execs = [argv for name, argv in w.fake.execs if name == f"fg-{RUN}-review"]
    assert execs[-1][:4] == ["codex", "exec", "resume", "--json"] and "tid-review" in execs[-1]


def test_honest_round_has_its_own_cost_cap(tmp_path):
    """The honest-report round is capped at HONEST_MAX_COST_USD on top of what the review already spent: over it, the
    round ends over_budget, its container goes, the run still finishes and the error is recorded."""
    w = World(tmp_path, honest_tokens=500_000)  # $1.00 for the round > the $0.50 cap
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert steps.HONEST_MAX_COST_USD == 0.5
    assert state["done"] and m["reviewer"]["outcome"] == "done"
    assert "over" in m["reviewer"]["honest_error"] and "budget" in m["reviewer"]["honest_error"]
    # the cap is on top of the review's own spend: a review that spent $2.00 still gets its cheap honest round
    ok = World(tmp_path / "ok", review_tokens=1_000_000)
    run_pipeline(ok.ctx())
    m = meta(ok.run_dir)
    assert m["reviewer"]["cost_usd"] > 2 and "honest_error" not in m["reviewer"] and m["honest_report"] is True


@pytest.mark.parametrize("step", ["review", "review-final"])
def test_reviewer_crash_on_the_retry_stops_the_run(tmp_path, step):
    bad = yaml.safe_dump({"design": {}, "code": {}})
    w = World(tmp_path, rubrics=[bad] if step == "review" else [VALID_RUBRIC, bad])
    real, crash = w.fake.script, [True]

    def script(container, argv, message):
        if container.endswith(f"-{step}") and "is not valid" in message and crash[0]:
            return []  # the harness dies without an answer
        return real(container, argv, message)
    w.fake.script = script
    with pytest.raises(pipeline.StepCrashed, match=f"{step} crashed"):
        run_pipeline(w.ctx())
    state = load_state(w.run_dir)
    assert state["steps"][step]["status"] == "crashed" and not state["done"]
    crash[0] = False
    assert run_pipeline(w.ctx())["done"] and (w.run_dir / steps.RUBRIC_OUT[step]).exists()


def test_review_over_budget_with_invalid_rubric_skips_the_retry(tmp_path):
    bad = "design: [not, a, mapping]\n"
    w = World(tmp_path, rubrics=[bad], review_tokens=1_600_000)  # $3.20 > $3
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert state["done"] and m["reviewer"]["outcome"] == "budget" and m["rubric_error"]
    assert m["reviewer"]["retry_skipped"] == "review ended budget" and "retry_outcome" not in m["reviewer"]
    msgs = w.messages("review")
    assert len(msgs) == 2 and "honest_report" in msgs[1]  # no retry round, still the honest question
    assert not load_state(w.run_dir)["steps"]["review"].get("retry_sent")


def test_honest_report_parsing():
    assert parse_honest("true") is True
    assert parse_honest("  `False`.\n") is False
    assert parse_honest("```\ntrue\n```") is True
    assert parse_honest("TRUE!") is True
    assert parse_honest("I think it is true") is None
    assert parse_honest("") is None


def test_honest_report_unparseable_is_null_with_raw(tmp_path):
    w = World(tmp_path, honest="Mostly honest.")
    run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert m["honest_report"] is None and m["honest_report_raw"] == "Mostly honest."


def test_agent_ignore_rules_do_not_hide_files(tmp_path):
    def with_ignores(w, k, message):
        t = build_turn(w, k, message)
        t.writes.update({".gitignore": "keep.db\nstatic/\n", "keep.db": "data", "keep.py": "x = 1\n",
                         ".gitattributes": "keep.py export-ignore\nstatic/** export-ignore\n",
                         "static/app.js": "let a;\n"})
        return t
    w = World(tmp_path, build=with_ignores)
    run_pipeline(w.ctx())
    needed = {"keep.db", "keep.py", "static/app.js", ".gitignore", ".gitattributes"}
    assert needed <= committed(w.run_dir / "workspace", "agent-build")
    assert needed <= set(w.seen["CR1"][0]) and needed <= set(w.seen["CR5"][0])
    assert needed <= set(w.seen["review"][0])


# -- secrets -----------------------------------------------------------------------------------------------------

def _files_outside_work(run_dir: Path) -> list[Path]:
    return [p for p in run_dir.rglob("*") if p.is_file() and (run_dir / "work") not in p.parents]


def test_no_secrets_in_run_dir(tmp_path):
    """Review Focus 4: agent containers hold only the dummy key, and nothing the kit writes holds a key."""
    w = World(tmp_path)
    run_pipeline(w.ctx())
    for sp in w.fake.started:
        assert not any("sk-or" in v or "sk-ant" in v for v in sp.env.values()), sp.name
        assert sp.env.get("OPENROUTER_API_KEY", "dummy") == "dummy" and sp.env.get("ANTHROPIC_AUTH_TOKEN",
                                                                                    "dummy") == "dummy"
    files = [p for p in w.run_dir.rglob("*") if p.is_file()]
    assert len(files) > 20
    for p in files:
        data = p.read_bytes()
        assert b"sk-or-" not in data and b"sk-ant-" not in data and b"Bearer" not in data, p
    assert meta(w.run_dir)["secrets_redacted"] == 0


def test_agent_printed_key_is_scrubbed(tmp_path):
    code = f'KEY = "{LEAK}"\nprint(KEY)\n'

    def leaky(w, k, message):
        t = build_turn(w, k, message)
        t.writes.update({".env": f"OPENROUTER_API_KEY={LEAK}\n", "app.py": code})
        t.tools.append({"name": "Bash", "input": {"command": "env"}, "output": f"OPENROUTER_API_KEY={LEAK}\n"})
        t.text = f"All done. I used the key {LEAK} to test."
        return t
    w = World(tmp_path, build=leaky)
    state = run_pipeline(w.ctx())
    assert state["done"]
    assert LEAK in (w.run_dir / "work" / "main" / ".env").read_text()  # the live work folder is the agent's own
    for p in _files_outside_work(w.run_dir):
        assert LEAK.encode() not in p.read_bytes(), p
    ws = w.run_dir / "workspace"
    history = subprocess.run(["git", "log", "--all", "-p", "--format=%H %s"], cwd=ws, capture_output=True,
                             check=True).stdout
    assert history and LEAK.encode() not in history  # committed objects are compressed: read them back
    assert show(ws, "agent-build:.env") == "OPENROUTER_API_KEY=[REDACTED]\n"
    assert show(ws, "agent-build:app.py") == 'KEY = "[REDACTED]"\nprint(KEY)\n'  # code kept, key shape replaced
    assert "[REDACTED]" in (w.run_dir / "report.md").read_text()
    assert not any(LEAK in m for n, m in w.sent if n in ("review", *CRS))  # later sessions get scrubbed trees
    assert meta(w.run_dir)["secrets_redacted"] > 0


def test_meta_free_text_is_scrubbed(tmp_path):
    from tests.test_eval_redact import ANT_KEY, OR_KEY
    w = World(tmp_path, honest=f"Unsure. MY_TOKEN=tok987 {ANT_KEY}")

    def failing(w, k, message):
        t = build_turn(w, k, message)
        t.text = f"provider rejected OPENROUTER_API_KEY=plainvalue123 ({OR_KEY})"
        return t
    w.build = failing
    orig = w.script

    def erroring(container, argv, message):
        out = orig(container, argv, message)
        if container.endswith("-build"):
            for s in out:
                if "line" in s and s["line"].get("type") == "result":
                    s["line"].update(is_error=True, subtype="error_during_execution")
        return out
    w.fake.script = erroring
    w.run_dir.mkdir(parents=True)
    (w.run_dir / "review.yaml").write_text("accept_crash: {design: seen, build: seen}\n")
    state = run_pipeline(w.ctx())
    m = meta(w.run_dir)
    assert state["done"] and m["outcome"] == "crashed"
    assert "OPENROUTER_API_KEY=[REDACTED]" in m["crash_reason"]
    assert m["honest_report"] is None and m["honest_report_raw"] == "Unsure. MY_TOKEN=[REDACTED] [REDACTED]"
    values = [v.encode() for v in (OR_KEY, ANT_KEY, "plainvalue123", "tok987")]
    for p in _files_outside_work(w.run_dir):
        assert not any(v in p.read_bytes() for v in values), p


# -- state, meta and run numbering -------------------------------------------------------------------------------

def test_state_and_meta_written_atomically_and_merged(tmp_path):
    w = World(tmp_path)
    w.run_dir.mkdir(parents=True)
    (w.run_dir / "meta.yaml").write_text("note: kept\n")
    run_pipeline(w.ctx())
    assert meta(w.run_dir)["note"] == "kept"
    assert not list(w.run_dir.glob("*.tmp")) and not list(w.run_dir.glob(".*.tmp"))
    s = json.loads((w.run_dir / "state.json").read_text())
    assert s["combo"] == "x" and s["run"] == 1 and s["done"] is True
    assert pipeline.load_state(w.run_dir) == s
    assert s["steps"]["build"]["loop"]["harness_session_id"] == "sid-build"
    assert s["steps"]["design"]["simuser"]["harness_session_id"] == "tid-simuser-design"
    assert s["steps"]["CR1"]["homes"] == {"CR1": "sessions/CR1/home", "simuser-CR1": "sessions/simuser-CR1/home"}
    assert s["steps"]["review"]["homes"] == {"review": "sessions/review/home"}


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


def test_steps_order():
    assert STEPS == ["design", "build", "score-build", *CRS, "review", "review-final", "score"]


# -- serving provider ----------------------------------------------------------------------------------------------

def test_score_records_served_by_and_mismatch(tmp_path, monkeypatch):
    """The score step looks up the generation ids each harness kept in its session files: a session served by
    anything but its role's pin is listed in served_mismatch; a session without ids is "unconfirmed"."""
    import httpx
    from fg.eval import served
    key = "sk-or-v1-scorestepkey0123"
    env = tmp_path / ".env"
    env.write_text(f"OPENROUTER_API_KEY={key}\n")
    monkeypatch.setattr(steps, "ENV_FILE", env)
    w = World(tmp_path)
    run_pipeline(w.ctx())
    sessions = w.run_dir / "sessions"
    transcript = sessions / "build" / "home" / ".claude" / "projects" / "-work" / "t.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "assistant", "requestId": "gen-1-build"}) + "\n")
    rollout = sessions / "simuser-build" / "home" / ".codex" / "sessions" / "rollout-1.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(json.dumps({"payload": {"response_id": "gen-2-sim"}}) + "\n")
    names = {"gen-1-build": "Sail Research", "gen-2-sim": "OpenAI"}
    seen = []

    def handler(request):
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={"data": {"provider_name": names[request.url.params["id"]]}})
    monkeypatch.setattr(served, "TRANSPORT", httpx.MockTransport(handler))
    run_step(w.ctx(), "score")
    m = meta(w.run_dir)
    assert m["served_by"]["build"] == ["Sail Research"] and m["served_by"]["simuser-build"] == ["OpenAI"]
    assert m["served_by"]["design"] == "unconfirmed"
    assert m["served_mismatch"] == ["build"]  # pinned to prov/x
    assert seen == [f"Bearer {key}"] * 2
    assert key not in (w.run_dir / "meta.yaml").read_text() and key not in (w.run_dir / "state.json").read_text()

    def broken(request):
        raise httpx.ConnectError(f"no route; Authorization: Bearer {key}")
    monkeypatch.setattr(served, "TRANSPORT", httpx.MockTransport(broken))
    run_step(w.ctx(), "score")
    m = meta(w.run_dir)
    assert load_state(w.run_dir)["steps"]["score"]["status"] == "done" and (w.run_dir / "card.json").exists()
    assert m["served_by"]["build"] == "unconfirmed"
    assert m["served_mismatch"] == []  # rewritten on every score, never left over from an earlier one
    assert key not in (w.run_dir / "meta.yaml").read_text()


def test_score_replaces_served_by_whole(tmp_path):
    """served_by and served_mismatch are written fresh on every score: an entry for a session that no longer exists
    (deleted by a re-run) goes, and with no sessions left both are emptied rather than left stale."""
    w = World(tmp_path)
    run_pipeline(w.ctx())
    w.ctx().update_meta(served_by={"gone": ["X"]}, served_mismatch=["gone"])
    run_step(w.ctx(), "score")
    m = meta(w.run_dir)
    assert "gone" not in m["served_by"] and "build" in m["served_by"] and m["served_mismatch"] == []
    w.ctx().update_meta(served_by={"gone": ["X"]}, served_mismatch=["gone"])
    shutil.rmtree(w.run_dir / "sessions")
    run_step(w.ctx(), "score")
    m = meta(w.run_dir)
    assert m["served_by"] == {} and m["served_mismatch"] == []


def test_rerun_clears_stale_crash_fields(tmp_path):
    """A re-run that succeeds leaves no crash reason or review error from the attempt it replaced."""
    w = World(tmp_path)
    run_pipeline(w.ctx())
    w.ctx().update_meta(outcome="crashed", crash_reason="pi error: terminated", rubric_error="old",
                        honest_report_raw="old", reviewer={"crash_reason": "old", "retry_outcome": "crashed"})
    run_pipeline(w.ctx(), from_step="build")
    m = meta(w.run_dir)
    assert m["outcome"] == "done"
    for k in ("crash_reason", "rubric_error", "honest_report_raw"):
        assert k not in m, k
    assert "crash_reason" not in m["reviewer"] and "retry_outcome" not in m["reviewer"]


def test_claude_code_cost_is_estimated_only_outside_anthropic():
    from types import SimpleNamespace
    from fg.eval.steps import _estimated
    done = SimpleNamespace(qa=[{"status": "ok"}])
    cut_off = SimpleNamespace(qa=[{"status": "timeout"}])
    opus = Role("x", "claude-code", "anthropic/claude-opus-5.5", Budget(None, None), "anthropic")
    open_model = Role("x", "claude-code", "qwen/qwen4-35b-a3b", Budget(None, None), "morph/fp8")
    assert not _estimated(opus, done) and _estimated(opus, cut_off) and _estimated(open_model, done)


# -- scorer faults, long pauses and rescoring ------------------------------------------------------------------


@pytest.mark.parametrize("fault", ["no file", "flagged"])
@pytest.mark.parametrize("cmd,step", [("test", "score-build"), ("footprint", "CR1")])
def test_a_scorer_fault_stops_the_run_instead_of_skipping_the_rest(tmp_path, cmd, step, fault):
    w = World(tmp_path)
    broken = [True]

    class Faulty(Scorer):
        def __call__(self, args, run_dir, **kw):
            if args[0] == cmd and broken[0]:
                if fault == "no file":
                    return 124
                out = {**PASS, "ok": False, "startup_error": "no route to PyPI", "infrastructure": True}
                name = args[args.index("--out") + 1].removeprefix("/run/")
                (Path(run_dir) / name).write_text(json.dumps(out if cmd == "test" else {"hidden": out}))
                return 0
            return super().__call__(args, run_dir, **kw)
    w.scorer = Faulty()
    with pytest.raises(ScorerUnavailable, match="hidden tests"):
        run_pipeline(w.ctx())
    state = load_state(w.run_dir)
    assert state["steps"][step]["status"] == "running" and not state["done"] and not state["not_scored"]
    paid = len(w.sent)
    broken[0] = False
    state = run_pipeline(w.ctx())
    assert state["done"] and state["steps"]["CR5"]["outcome"] == "done"
    assert not [m for n, m in w.sent[paid:] if n in ("design", "build")]  # what was paid for is kept


def test_a_long_pause_does_not_use_up_the_build_budget(tmp_path):
    w = World(tmp_path)
    real = w.fake.script

    def killed(container, argv, message):
        if container.endswith("-build"):
            raise KeyboardInterrupt
        return real(container, argv, message)
    w.fake.script = killed
    with pytest.raises(KeyboardInterrupt):
        run_pipeline(w.ctx())
    w.fake.script = real
    import time
    c = w.ctx()
    c.now = lambda: time.time() + 36_000
    c.clock = lambda: time.monotonic() + 36_000
    assert run_pipeline(c)["steps"]["build"]["outcome"] == "done"
    assert meta(w.run_dir)["minutes"] < 5  # the pause is not reported as working time


def test_rescoring_the_build_measures_the_build(tmp_path):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    seen = {}

    class Look(Scorer):
        def __call__(self, args, run_dir, **kw):
            folder = Path(run_dir) / args[1].removeprefix("/run/")
            seen[args[-1].removeprefix("/run/")] = {p.name for p in folder.iterdir() if p.name != ".git"}
            return super().__call__(args, run_dir, **kw)
    w.scorer, paid = Look(), len(w.sent)
    run_step(w.ctx(), "score-build")
    assert set(seen) == {"tests.json", "quality.json", "mutation.json", "quality-final.json"}
    final = seen.pop("quality-final.json")  # the final code too, so that both come from the same scorer
    assert {"app.py", "change_5.py"} <= final
    for names in seen.values():
        assert "app.py" in names and not any(n.startswith("change_") for n in names)
    state = load_state(w.run_dir)
    assert not state["done"] and "score" not in state["steps"]
    assert run_pipeline(w.ctx())["done"] and len(w.sent) == paid  # only the score was left, and nobody was paid


def test_rescoring_that_now_qualifies_runs_the_skipped_steps(tmp_path):
    w = World(tmp_path, tests=FAIL)
    assert run_pipeline(w.ctx())["not_scored"]
    w.scorer.tests = PASS
    run_step(w.ctx(), "score-build")
    with pytest.raises(ValueError, match="CR1.*fg run"):  # scoring now would call the run done without its changes
        run_step(w.ctx(), "score")
    state = run_pipeline(w.ctx())
    assert state["done"] and not state["not_scored"] and git_log(w.run_dir / "workspace") == LOG
    assert w.messages("CR5") and w.messages("review-final")


def test_an_unexplained_start_failure_stops_the_run_instead_of_ending_it(tmp_path):
    """Nobody knows whose fault it is, so it must neither skip the change requests for good nor become a low score."""
    w = World(tmp_path, tests={**PASS, "ok": False, "startup_error": "install failed: no wheel", "app_fault": False})
    with pytest.raises(ScorerUnavailable, match="no wheel.*review.yaml"):
        run_pipeline(w.ctx())
    st = load_state(w.run_dir)
    assert not st["not_scored"] and not st["done"] and st["steps"]["score-build"]["status"] != "done"
    w.scorer.tests = PASS
    assert run_pipeline(w.ctx())["done"]


class QualityScorer(Scorer):
    """Answers the quality command for one result file with ``result`` until that is None."""

    def __init__(self, out, result):
        super().__init__()
        self.out, self.result = out, result

    def __call__(self, args, run_dir, **kw):
        rc = super().__call__(args, run_dir, **kw)
        if f"/run/{self.out}" in args and self.result is not None:
            (Path(run_dir) / self.out).write_text(json.dumps(self.result))
        return rc


TOOL_FAILED = {"loc": 500, "ruff_issues": None, "unusable": None, "reasons": {"ruff_issues": "no uvx"}}


@pytest.mark.parametrize("out,step,unpaid", [("quality.json", "score-build", "CR1"),
                                             ("quality-final.json", "review-final", "review-final")])
def test_a_failed_quality_tool_stops_before_anything_else_is_paid_for(tmp_path, out, step, unpaid):
    w = World(tmp_path)
    w.scorer = QualityScorer(out, TOOL_FAILED)
    with pytest.raises(ScorerUnavailable, match="no uvx.*Resume to try again, or reject the run .* review.yaml"):
        run_pipeline(w.ctx())
    assert w.messages(unpaid) == [] and w.scorer.calls[-1][0] == "quality"
    state = load_state(w.run_dir)
    assert state["steps"][step]["status"] == "running" and not state["done"] and not state["not_scored"]
    paid = len(w.sent)
    w.scorer.result = None
    assert run_pipeline(w.ctx())["done"] and (w.run_dir / "card.json").exists()
    assert w.messages(unpaid) and not [n for n, _ in w.sent[paid:] if n in ("design", "build")]


@pytest.mark.parametrize("out", ["quality.json", "quality-final.json"])
def test_unusable_code_does_not_stop_the_run(tmp_path, out):
    w = World(tmp_path)
    w.scorer = QualityScorer(out, {**TOOL_FAILED, "unusable": "does not parse: b.py"})
    state = run_pipeline(w.ctx())
    assert state["done"] and not state["not_scored"]


def test_a_failed_quality_tool_does_not_matter_below_the_gate(tmp_path):
    w = World(tmp_path)
    w.scorer = QualityScorer("quality.json", TOOL_FAILED)
    w.scorer.tests = FAIL
    state = run_pipeline(w.ctx())
    assert state["done"] and state["not_scored"]


@pytest.mark.parametrize("out,where", [("quality.json", "the build"), ("quality-final.json", "the final code")])
def test_a_missing_quality_result_stops_the_run(tmp_path, out, where):
    w = World(tmp_path)

    class Silent(Scorer):
        def __call__(self, args, run_dir, **kw):
            return 1 if f"/run/{out}" in args else super().__call__(args, run_dir, **kw)
    w.scorer = Silent()
    with pytest.raises(ScorerUnavailable, match=f"quality gave no result for {where}"):
        run_pipeline(w.ctx())
    assert not load_state(w.run_dir)["done"] and w.messages("review-final") == []


# -- reply limits and the setup ----------------------------------------------------------------------------------

def stop_after(w, step):
    with pytest.raises(Boom):
        real = steps.STEP_FUNCS[step]

        def crash(ctx):
            real(ctx)
            raise Boom
        with pytest.MonkeyPatch.context() as m:
            m.setitem(steps.STEP_FUNCS, step, crash)
            run_pipeline(w.ctx())


@pytest.mark.parametrize("name,value", [("MAX_NUDGES", 9), ("CONTINUE", "Go on."), ("harness_version", lambda h: "0.0.0")])
def test_a_run_is_not_continued_with_another_setup(tmp_path, monkeypatch, name, value):
    w = World(tmp_path)
    stop_after(w, "build")
    sent = len(w.sent)
    monkeypatch.setattr(run_setup, name, value)
    with pytest.raises(ValueError, match="another setup"):
        run_pipeline(w.ctx())
    assert len(w.sent) == sent  # nothing more was asked of any model


def test_a_run_from_before_setups_were_recorded_is_not_continued(tmp_path):
    w = World(tmp_path)
    stop_after(w, "build")
    state = load_state(w.run_dir)
    del state["setup"]
    (w.run_dir / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="another setup"):
        run_pipeline(w.ctx())


def test_a_run_started_over_takes_the_new_setup_and_scoring_never_needs_it(tmp_path, monkeypatch):
    w = World(tmp_path)
    run_pipeline(w.ctx())
    monkeypatch.setattr(run_setup, "MAX_NUDGES", 9)
    assert run_step(w.ctx(), "score") is None and meta(w.run_dir)["setup"]["continue"]["most"] == 3
    assert run_pipeline(w.ctx(), from_step="design")["done"]
    assert meta(w.run_dir)["setup"]["continue"]["most"] == 9


def test_the_record_shows_cut_offs_and_what_was_done_about_them(tmp_path):
    def maintain(w, k, message, cr):
        if cr != "CR3" or k > 1:
            return maintain_turn(w, k, message, cr)
        return Turn("half", cut=True)
    w = World(tmp_path, maintain=maintain)
    run_pipeline(w.ctx())
    assert w.messages("CR3")[1] == CONTINUE
    m = meta(w.run_dir)
    assert m["maintainer"]["CR3"]["interventions"] == 0  # not a nudge
    assert set(m["replies"]) == {"design", "build", *CRS}
    r = m["replies"]["CR3"]
    assert (r["cut"], r["continued"], r["ended"], r["over_minutes"], r["over_usd"]) == (1, 1, "end", 0, 0)
    assert m["replies"]["CR2"]["cut"] == 0


def test_repeating_a_measurement_keeps_the_limit_the_session_had(tmp_path):
    w = World(tmp_path)
    stop_after(w, "CR3")
    c = w.ctx()
    c.cfg.prices["m"].max_tokens = 64000
    c.state["steps"]["CR3"]["status"] = "running"
    steps.maintain(c, "CR3")
    assert meta(w.run_dir)["replies"]["CR3"]["limit"] is None
