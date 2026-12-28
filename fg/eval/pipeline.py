"""One run of the stage 2 pipeline (design → build → score-build → change requests → review → review-final → score), resumable.

Each step records itself in ``state.json`` (written atomically). A step that drives a session keeps its turn-loop
state there (harness session id, rounds, the message to send next), so a resumed run starts a new container on
the same home and work folders and drives on. The per-step work lives in ``fg.eval.steps``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

from fg import ROOT
from fg.eval import steps
from fg.eval.config import KitConfig, Role
from fg.eval.redact import scrub_obj
from fg.eval.scorer import run_fg
from fg.evidence import collect
from fg.harness import images
from fg.harness.containers import Containers
from fg.harness.session import Harness
from fg.harness.types import Session
from fg.run_artifacts import REVIEW, package_pins
from fg.validity import read_review, rejected

CRS = steps.CRS
STEPS = ["design", "build", "score-build", *CRS, "review", "review-final", "score"]
RUNS = ROOT / "runs"
SKIPPED_WHEN_NOT_SCORED = (*CRS, "review", "review-final")


def atomic_write(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def load_state(run_dir: Path) -> dict | None:
    p = Path(run_dir) / "state.json"
    return json.loads(p.read_text()) if p.exists() else None


@dataclass
class RunContext:
    run_dir: Path
    combo: str
    n: int
    cfg: KitConfig
    containers: Containers
    score_fn: Callable = run_fg
    evidence_fn: Callable = collect  # test evidence for the scorecard
    now: Callable[[], float] = time.time  # for the record
    clock: Callable[[], float] = time.monotonic  # for time limits: stands still while the computer sleeps
    batch: str | None = None  # the batch a new run belongs to; a resumed run keeps its own
    progress: Callable[[str], None] = field(default=lambda _message: None, repr=False)
    state: dict = field(init=False)
    _harness: Harness | None = field(init=False, default=None)

    def __post_init__(self):
        self.run_dir = Path(self.run_dir)
        self.state = load_state(self.run_dir) or {"combo": self.combo, "run": self.n, "steps": {},
                                                  "not_scored": False, "done": False,
                                                  **({"batch": self.batch} if self.batch else {})}
        roles = {r.name: {"harness": r.harness, "model": r.model, "backend": r.backend,
                          "provider": r.provider, "reasoning_effort": r.reasoning_effort}
                 for r in self.run_roles()}
        if "roles" in self.state and self.state["roles"] != roles:
            raise ValueError(f"{self.run_dir}: role configuration changed; use a new combo name for a different eval")
        self.state["roles"] = roles

    # -- state and meta ----------------------------------------------------------------------------------------

    def save(self) -> None:
        atomic_write(self.run_dir / "state.json", json.dumps(self.state, indent=2))

    def step(self, key: str) -> dict:
        return self.state["steps"].setdefault(key, {"status": "running"})

    def report_progress(self, message: str) -> None:
        self.progress(f"run {self.combo}/{self.n} {message}")

    def meta(self) -> dict:
        p = self.run_dir / "meta.yaml"
        return (yaml.safe_load(p.read_text()) or {}) if p.exists() else {}

    def update_meta(self, **fields) -> dict:
        """Merge into meta.yaml (one level deep for mappings); never overwrites it wholesale. Every value gets the
        full secret scrub (free text such as crash reasons, rubric errors and skipped paths comes from agents or
        providers); the main sources are scrubbed where they are produced, so this is a backstop."""
        return self._write_meta(fields, merge=True)

    def replace_meta(self, **fields) -> dict:
        """As update_meta, but each named key is replaced whole (a mapping is not merged with the old one)."""
        return self._write_meta(fields, merge=False)

    def drop_meta(self, *keys: str) -> dict:
        """Remove top-level keys (a re-run's success must not keep the failure fields of the attempt it replaced)."""
        m = self.meta()
        for k in keys:
            m.pop(k, None)
        atomic_write(self.run_dir / "meta.yaml", yaml.safe_dump(m, sort_keys=False, allow_unicode=True))
        return m

    def _write_meta(self, fields: dict, merge: bool) -> dict:
        fields = scrub_obj(fields)[0]
        m = self.meta()
        for k, v in fields.items():
            m[k] = {**m[k], **v} if merge and isinstance(v, dict) and isinstance(m.get(k), dict) else v
        atomic_write(self.run_dir / "meta.yaml", yaml.safe_dump(m, sort_keys=False, allow_unicode=True))
        return m

    def record_round(self, session: str, k: int, items: list[dict]) -> None:
        """Keep a finished round's (scrubbed) items; a re-sent round replaces the interrupted one."""
        atomic_write(self.run_dir / "sessions" / session / "rounds" / f"{k:04d}.json", json.dumps(items))

    def rounds(self, session: str) -> list[dict]:
        """Every recorded item of a session, round by round."""
        folder = self.run_dir / "sessions" / session / "rounds"
        return [i for p in sorted(folder.glob("*.json")) for i in json.loads(p.read_text())] \
            if folder.is_dir() else []

    # -- roles and sessions ------------------------------------------------------------------------------------

    @property
    def run_id(self) -> str:
        return f"{self.combo}-{self.n}"

    @property
    def builder(self) -> Role:
        return self.cfg.combos[self.combo]

    @property
    def designer(self) -> Role:
        return self.cfg.designer(self.combo)

    @property
    def maintainer(self) -> Role:
        return self.cfg.maintainer(self.combo)

    def run_roles(self) -> list[Role]:
        return [self.designer, self.builder, self.maintainer, self.cfg.roles["simuser"], self.cfg.roles["reviewer"]]

    @property
    def harness(self) -> Harness:
        """The run's one Harness: every role runs in the agent image; the adapter comes from each session's role."""
        if self._harness is None:
            self._harness = Harness(self.containers, self.cfg.prices, images.image_tag("agent"), now=self.clock)
        return self._harness

    def session(self, name: str, role: Role, work: Path, judge: bool = False) -> Session:
        return Session(name, role, self.run_dir / "sessions" / name / "home", Path(work),
                       f"fg-{self.run_id}-{name}", self.run_id, judge=judge,
                       packages=None if judge else package_pins(self.run_dir))


# -- runs ----------------------------------------------------------------------------------------------------


def _run_dirs(combo_dir: Path) -> list[Path]:
    combo_dir = Path(combo_dir)
    if not combo_dir.is_dir():
        return []
    return sorted((p for p in combo_dir.iterdir() if p.is_dir() and p.name.isdigit()), key=lambda p: int(p.name))


def next_run_numbers(combo_dir: Path, n: int) -> list[int]:
    """n fresh run numbers after the highest existing one (never reusing a number)."""
    dirs = _run_dirs(combo_dir)
    start = int(dirs[-1].name) + 1 if dirs else 1
    return list(range(start, start + n))


def unfinished_runs(combo_dir: Path) -> list[Path]:
    """Runs to resume; one that a person rejected in review.yaml stays as it is."""
    return [d for d in _run_dirs(combo_dir) if not (load_state(d) or {}).get("done") and not rejected(d)]


# -- running -------------------------------------------------------------------------------------------------


def _rewind(ws: Path, rev: str, tags: list[str]) -> None:
    """Reset the workspace to ``rev`` and drop the tags of the commits after it."""
    if not steps.has_tag(ws, rev):
        return
    steps.git(ws, "reset", "-q", "--hard", rev)
    for tag in tags:
        subprocess.run(["git", "tag", "-d", tag], cwd=ws, capture_output=True)


def _reset(ctx: RunContext, names: list[str]) -> None:
    """Forget the given steps so they run again (explicit re-run only): their sessions, work folders and commits."""
    ws, work = ctx.run_dir / "workspace", ctx.run_dir / "work"
    for name in names:
        ctx.state["steps"].pop(name, None)
        for session in (name, f"simuser-{name}"):
            shutil.rmtree(ctx.run_dir / "sessions" / session, ignore_errors=True)
        if name == "design":
            shutil.rmtree(work / "main", ignore_errors=True)
            shutil.rmtree(ws, ignore_errors=True)
        elif name == "build":
            _rewind(ws, "agent-design", ["agent-build", *CRS])
            if steps.has_tag(ws, "agent-design"):  # the build starts again from the design session's folder
                shutil.rmtree(work / "main", ignore_errors=True)
                steps._export(ws, "agent-design", work / "main")
        elif name == "score-build":
            ctx.state["not_scored"] = False
            # The score is out of date, and steps skipped because the old build failed may be needed now.
            for other in [s for s, e in ctx.state["steps"].items() if s == "score" or e.get("skipped")]:
                ctx.state["steps"].pop(other)
        elif name in CRS:
            i = CRS.index(name)
            _rewind(ws, "agent-build" if i == 0 else CRS[i - 1], CRS[i:])
            shutil.rmtree(work / name, ignore_errors=True)
            (ctx.run_dir / f"footprint-{name}.json").unlink(missing_ok=True)
        elif name == "review":
            shutil.rmtree(work / "review", ignore_errors=True)
        elif name == "review-final":
            shutil.rmtree(work / "review-final", ignore_errors=True)
            shutil.rmtree(work / steps.FINAL_TREE, ignore_errors=True)
            (ctx.run_dir / "quality-final.json").unlink(missing_ok=True)
    ctx.state["done"] = False
    ctx.save()


def _check_step(step: str) -> None:
    if step not in STEPS:
        raise ValueError(f"unknown step {step!r}; expected one of {', '.join(STEPS)}")


class StepCrashed(Exception):
    """A step crashed (provider, harness or simulated user). The run is saved; running it again retries the step."""


def _check_crash(ctx: RunContext, step: str, entry: dict) -> None:
    """Stop the run on a crashed step: later steps would cost money and be judged without the crashed one's work."""
    # A review's second attempt ends in retry_outcome; its crash matters only if it left no valid rubric.
    retry_lost = entry.get("retry_outcome") == "crashed" and not (ctx.run_dir / steps.RUBRIC_OUT[step]).is_file()
    if entry.get("outcome") != "crashed" and not retry_lost:
        return
    if step in read_review(ctx.run_dir).get("accept_crash", {}):
        ctx.report_progress(f"{step} crashed; accepted in {REVIEW}")
        return
    entry["status"] = "crashed"
    ctx.save()
    reason = (entry.get("loop") or {}).get("crash_reason") or "no reason recorded"
    raise StepCrashed(f"{ctx.run_id}: {step} crashed: {reason}")


def _run_step(ctx: RunContext, step: str) -> None:
    previous = ctx.state["steps"].get(step, {})
    if previous.get("status") == "crashed":
        if step in read_review(ctx.run_dir).get("accept_crash", {}):
            previous["status"] = "done"
            ctx.save()
            return
        _reset(ctx, [step])
    if ctx.state["steps"].get(step, {}).get("status") == "done":
        _reset(ctx, [step])
    resuming = ctx.state["steps"].get(step, {}).get("status") == "running"
    stage = f"[{STEPS.index(step) + 1}/{len(STEPS)}] {step}"
    entry = ctx.step(step)
    if ctx.state["not_scored"] and step in SKIPPED_WHEN_NOT_SCORED:
        entry["skipped"] = True
        result = "skipped (build did not qualify for scoring)"
    else:
        ctx.save()
        action = "resuming" if resuming else "starting"
        ctx.report_progress(f"{stage} {action}")
        started = time.monotonic()
        steps.STEP_FUNCS[step](ctx)
        result = f"finished ({time.monotonic() - started:.1f}s)"
        _check_crash(ctx, step, entry)
    entry["status"] = "done"
    ctx.save()
    ctx.report_progress(f"{stage} {result}")


def _finish(ctx: RunContext) -> None:
    """A finished run's networks and proxies go; an unfinished one keeps them for the resume."""
    if ctx.state["done"]:
        ctx.containers.teardown_run(ctx.run_id)


def run_step(ctx: RunContext, step: str) -> None:
    _check_step(step)
    left = [s for s in STEPS[:-1] if ctx.state["steps"].get(s, {}).get("status") != "done"]
    if step == "score" and left:  # scoring marks the run as done
        raise ValueError(f"{ctx.run_id} cannot be scored: {', '.join(left)} not done. Finish it with `fg run`")
    ctx.report_progress("setting up containers")
    ctx.containers.ensure_run(ctx.run_id)
    _run_step(ctx, step)
    _finish(ctx)


def run_pipeline(ctx: RunContext, from_step: str | None = None) -> dict:
    if from_step is not None:
        _check_step(from_step)
    ctx.report_progress("setting up containers")
    ctx.containers.ensure_run(ctx.run_id)
    if from_step is not None:
        _reset(ctx, STEPS[STEPS.index(from_step):])
    ctx.save()
    for step in STEPS:
        if ctx.state["steps"].get(step, {}).get("status") != "done":
            _run_step(ctx, step)
    _finish(ctx)
    return ctx.state
