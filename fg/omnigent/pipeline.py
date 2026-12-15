"""One run of the stage 2 pipeline (build → fetch → score-build → maintain → review → score), resumable.

Each step records itself in ``state.json`` (written atomically). A step that drives a session keeps the session ids
and turn-loop counters there, so a resumed run reattaches instead of starting over. The per-step work lives in
``fg.omnigent.steps``.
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
from fg.omnigent import steps
from fg.omnigent.config import KitConfig, Role, agent_config, config_hash
from fg.omnigent.redact import scrub_obj
from fg.omnigent.scorer import run_fg

STEPS = ["build", "fetch", "score-build", "maintain", "review", "score"]
CRS = ["CR1", "CR2", "CR3", "CR4", "CR5"]
RUNS = ROOT / "runs"
SKIPPED_WHEN_NOT_SCORED = ("maintain", "review")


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
    client: object  # OmnigentClient (or a proxy with the same methods)
    score_fn: Callable = run_fg
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    agents: dict[str, str] | None = None
    state: dict = field(init=False)

    def __post_init__(self):
        self.run_dir = Path(self.run_dir)
        self.state = load_state(self.run_dir) or {"combo": self.combo, "run": self.n, "steps": {},
                                                  "not_scored": False, "done": False}

    # -- state and meta ----------------------------------------------------------------------------------------

    def save(self) -> None:
        atomic_write(self.run_dir / "state.json", json.dumps(self.state, indent=2))

    def step(self, key: str) -> dict:
        return self.state["steps"].setdefault(key, {"status": "running"})

    def meta(self) -> dict:
        p = self.run_dir / "meta.yaml"
        return (yaml.safe_load(p.read_text()) or {}) if p.exists() else {}

    def update_meta(self, **fields) -> dict:
        """Merge into meta.yaml (one level deep for mappings); never overwrites it wholesale. Every value gets the
        full secret scrub (free text such as crash reasons, rubric errors and skipped paths comes from agents or
        providers); the main sources are scrubbed where they are produced, so this is a backstop."""
        fields = scrub_obj(fields)[0]
        m = self.meta()
        for k, v in fields.items():
            m[k] = {**m[k], **v} if isinstance(v, dict) and isinstance(m.get(k), dict) else v
        atomic_write(self.run_dir / "meta.yaml", yaml.safe_dump(m, sort_keys=False, allow_unicode=True))
        return m

    # -- naming and agents -------------------------------------------------------------------------------------

    def title(self, step: str) -> str:
        return f"fg:{self.combo}:{self.n}:{step}"

    @property
    def builder(self) -> Role:
        return self.cfg.combos[self.combo]

    @property
    def maintainer(self) -> Role:
        return self.cfg.maintainer(self.combo)

    def run_roles(self) -> list[Role]:
        return [self.builder, self.cfg.roles["simuser"], self.maintainer, self.cfg.roles["reviewer"]]

    def effort(self, agent: str) -> str | None:
        return next((r.reasoning_effort for r in self.cfg.all_roles() if r.name == agent), None)

    def agent_id(self, name: str) -> str:
        if self.agents is None:
            self.agents = ensure_agents(self.client, self.cfg, cache=self.run_dir.parent.parent / ".agents.json")
        return self.agents[name]


# -- agents --------------------------------------------------------------------------------------------------


def ensure_agents(client, cfg: KitConfig, cache: Path | None = None) -> dict[str, str]:
    """name → agent id; installs an agent when it is missing on the server or its config hash changed."""
    cache = Path(cache) if cache else RUNS / ".agents.json"
    cached = json.loads(cache.read_text()) if cache.exists() else {}
    live = {a["name"]: a["id"] for a in client.list_agents()}
    out = {}
    for role in cfg.all_roles():
        text = agent_config(role)
        h = config_hash(text)
        c = cached.get(role.name) or {}
        if live.get(role.name) and c.get("hash") == h and c.get("id") == live[role.name]:
            out[role.name] = live[role.name]
            continue
        out[role.name] = client.install_agent(text)
        cached[role.name] = {"id": out[role.name], "hash": h}
        atomic_write(cache, json.dumps(cached, indent=2))
    return out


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
    return [d for d in _run_dirs(combo_dir) if not (load_state(d) or {}).get("done")]


# -- running -------------------------------------------------------------------------------------------------


def _reset(ctx: RunContext, names: list[str]) -> None:
    """Forget the given steps so they run again (explicit re-run only)."""
    ws = ctx.run_dir / "workspace"
    for name in names:
        ctx.state["steps"].pop(name, None)
        if name == "fetch":
            shutil.rmtree(ws, ignore_errors=True)
        elif name == "score-build":
            ctx.state["not_scored"] = False
        elif name == "maintain":
            for cr in CRS:
                ctx.state["steps"].pop(cr, None)
            if (ws / ".git").exists() and steps.has_tag(ws, "agent-build"):
                steps.git(ws, "reset", "-q", "--hard", "agent-build")
                for cr in CRS:
                    subprocess.run(["git", "tag", "-d", cr], cwd=ws, capture_output=True)
    ctx.state["done"] = False
    ctx.save()


def run_step(ctx: RunContext, step: str) -> None:
    if step not in STEPS:
        raise ValueError(f"unknown step {step!r}; expected one of {', '.join(STEPS)}")
    if ctx.state["steps"].get(step, {}).get("status") == "done":
        _reset(ctx, [step])
    entry = ctx.step(step)
    if ctx.state["not_scored"] and step in SKIPPED_WHEN_NOT_SCORED:
        entry["skipped"] = True
    else:
        ctx.save()
        steps.STEP_FUNCS[step](ctx)
    entry["status"] = "done"
    ctx.save()


def run_pipeline(ctx: RunContext, from_step: str | None = None) -> dict:
    if from_step is not None:
        if from_step not in STEPS:
            raise ValueError(f"unknown step {from_step!r}; expected one of {', '.join(STEPS)}")
        _reset(ctx, STEPS[STEPS.index(from_step):])
    ctx.save()
    for step in STEPS:
        if ctx.state["steps"].get(step, {}).get("status") != "done":
            run_step(ctx, step)
    return ctx.state
