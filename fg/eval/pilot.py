"""The pilot: is each hard change neither trivial nor impossible? (docs/runbook.md)

Every session starts from the reference as it stands before one hard change, so a weak first build does not blur the
answer. runs/.pilot/<name>/pilot.json records what a pilot set out to do; each attempt is a folder
<change>/<combo>/<n>. Pilot sessions are never scored or compared with real runs.
"""
import fcntl
import hashlib
import json
import random
import shutil
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from statistics import mean

import yaml

from fg import PRIVATE, ROOT, __version__
from fg.batches import BatchError, _ask, _run_dirs
from fg.changes import CRS, HARD, SET
from fg.eval import pipeline, steps
from fg.eval.scorer import ScorerUnavailable, scorer_image
from fg.eval.setup import setup
from fg.eval.turnloop import MaintainPolicy
from fg.harness.images import image_tag
from fg.run_artifacts import PACKAGES, TASK_VERSION
from fg.runner import HIDDEN_TESTS
from fg.scoring import CONFIG, check_results, inventory
from fg.validate import LATER, REFERENCE, reference_at
from fg.validity import read_review, rejected

NOTES = PRIVATE / "pilot"
RECORD, RESULT = "pilot.json", "result.json"
COMBOS, REPEATS, KEEP = 3, 3, range(2, 8)  # a change is kept if 2 to 7 of 9 attempts succeed, 3 each by 3 combinations
INPUTS = {".py", ".md", ".sh", ".txt"}
JUDGES = ("runner.py", "tagplugin.py", "footprint.py", "sandbox.py", "packages.py", "eval/pilot.py")  # in fg/


class PilotPolicy(MaintainPolicy):
    classified = False  # no simulated user: the prompt says not to ask, so a question gets no answer


class PilotContext(pipeline.RunContext):
    @property
    def run_id(self) -> str:  # its containers and networks must never be those of a real run
        cr, pilot = self.run_dir.parents[1], self.run_dir.parents[2].name
        return f"p{pilot.replace('-', '')}-{cr.name.lower()}-{self.combo}-{self.n}"


def prepare(run_dir: Path, combo: str, cr: str) -> None:
    """A run folder that looks as if the changes before ``cr`` had just been made: by the reference."""
    before = CRS[:CRS.index(cr)]
    ws = run_dir / "workspace"
    shutil.rmtree(ws, ignore_errors=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fg-pilot-") as tmp:
        shutil.copytree(reference_at(before, Path(tmp) / "app"), ws)
    notes = [NOTES / "design.md", *(NOTES / f"{done}.md" for done in before if done in HARD)]
    steps.seed(ws, {"contract.md": steps.task_file("contract.md").read_text(),
                    "requirements.txt": steps.task_file(PACKAGES).read_text(),
                    "docs/design.md": "".join(p.read_text() for p in notes if p.is_file())})
    shutil.copy(steps.task_file(PACKAGES), run_dir / PACKAGES)
    (run_dir / "meta.yaml").write_text(yaml.safe_dump({"combo": combo, "run": int(run_dir.name) if run_dir.name.isdigit() else 1,
                                                       "task_version": TASK_VERSION, "kit_version": __version__, "pilot": cr}))
    steps._commit(ws, before[-1], before[-1])


def digest(changes: list[str]) -> str:
    """Of everything that decides what an attempt is given and how it is judged."""
    h = hashlib.sha256(json.dumps([changes, SET], sort_keys=True).encode())
    folders = [REFERENCE, LATER, HIDDEN_TESTS, NOTES, steps.CHANGES]
    files = [p for f in folders for p in sorted(f.rglob("*")) if p.suffix in INPUTS and not {"__pycache__", ".fg-venv"} & set(p.parts)]
    files += [*(steps.task_file(n) for n in ("contract.md", "maintainer-prompt.md", PACKAGES)), CONFIG,
              *(ROOT / "fg" / n for n in JUDGES)]
    h.update(f"{steps.AGENT_INSTRUCTION}\0{image_tag('agent')}\0{scorer_image()}".encode())
    for path in files:
        h.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()[:16]


def _setup(cfg, combo: str) -> dict:
    """Everything about a combination that can change what its sessions do or cost."""
    role = cfg.maintainer(combo)
    backend, price = cfg.backends.get(role.backend), cfg.prices.get(role.model)
    return {**asdict(role), "backend_route": repr(backend), "price": asdict(price) if price else None,
            "setup": setup(role, cfg.prices)}


def _record(folder: Path) -> dict:
    return json.loads((folder / RECORD).read_text())


def _result(attempt: Path) -> dict | None:
    path = attempt / RESULT
    if path.is_file():
        return json.loads(path.read_text())
    if rejected(attempt):  # a person found that it can never be measured
        return {"lost": True, "passed": False, "fault": read_review(attempt)["invalid"]}
    return None


def _attempts(folder: Path, cr: str, combo: str) -> tuple[list[dict], int, Path | None]:
    """(results that count, attempts lost to a fault that says nothing about the model, unfinished attempt)."""
    dirs = _run_dirs(folder / cr / combo)
    results = [r for d in dirs if (r := _result(d))]
    return ([r for r in results if not r["lost"]], sum(r["lost"] for r in results),
            next((d for d in dirs if _result(d) is None), None))


def _outstanding(folder: Path) -> dict[tuple[str, str], int]:
    """How many attempts each change and combination still needs. More than planned is refused: it could stand in for one
    that another combination is missing, and choosing which to drop would be choosing the result."""
    out = {}
    for pair, planned in Counter(tuple(s) for s in _record(folder)["order"]).items():
        out[pair] = planned - len(_attempts(folder, *pair)[0])
        if out[pair] < 0:
            raise BatchError(f"pilot {folder.name}: {'/'.join(pair)} has {planned - out[pair]} counted attempts but {planned} were "
                             "planned. Was an attempt ruled out in review.yaml, repeated, and then allowed again?")
    return out


def summary(folder: Path) -> dict[str, dict]:
    """Per change: how many attempts passed, of how many. Never which model's: the rule must not depend on it."""
    _outstanding(folder)
    order, out = [tuple(s) for s in _record(folder)["order"]], {}
    for cr in sorted({cr for cr, _ in order}):
        planned = sorted(order.count((cr, combo)) for combo in {c for x, c in order if x == cr})
        found = [_attempts(folder, cr, combo) for combo in sorted({c for x, c in order if x == cr})]
        done = [r for results, _, _ in found for r in results]
        passed = sum(r["passed"] for r in done)
        out[cr] = {"passed": passed, "attempts": len(done), "lost": sum(lost for _, lost, _ in found),
                   "keep": passed in KEEP if planned == [REPEATS] * COMBOS and len(done) == REPEATS * COMBOS else None}
    return out


def report(folder: Path) -> str:
    lines = [f"Pilot {folder.name}"]
    for cr, s in summary(folder).items():
        word = {True: "keep", False: "adjust and try again", None: f"no verdict: the rule needs {COMBOS} combinations with {REPEATS} attempts each"}[s["keep"]]
        lines.append(f"  {cr}: {s['passed']} of {s['attempts']} attempts succeeded, {word}" +
                     (f" ({s['lost']} lost to a provider or harness fault)" if s["lost"] else ""))
    return "\n".join(lines)


def _past(combo_dir: Path) -> list[float]:
    """What a session for one change cost this combination in saved runs."""
    metas = [yaml.safe_load(p.read_text()) or {} for d in _run_dirs(combo_dir) if (p := d / "meta.yaml").is_file()]
    return [r["cost_usd"] for m in metas for r in (m.get("maintainer") or {}).values() if r.get("cost_usd")]


def _describe(runs: Path, cfg, order: list, title: str, left: dict[str, int]) -> str:
    lines, limit, uncapped = [title], 0.0, []
    for combo, n in left.items():
        most = cfg.maintainer(combo).budget.max_cost_usd
        past = _past(runs / combo)
        if most is None:
            uncapped.append(combo)
        limit += n * (most or 0)
        lines.append(f"  {combo}: {n} sessions, " + (f"estimate ${n * mean(past):.2f}, from what its easier changes cost in saved runs"
                                                     if past else "cost unknown (no saved runs)"))
    limits = [f"cost limits add up to ${limit:.2f}"] if limit else []
    limits += [f"no cost limit for {', '.join(uncapped)}"] if uncapped else []
    lines += ["  Each session is given the reference solution as it stands before its change, and sends it to the model's provider.",
              f"  Total: {sum(left.values())} sessions; {'; '.join(limits)}",
              "  A limit is checked after each reply, so a session can pass it a little. Attempts lost to a fault are repeated and cost extra."]
    return "\n".join(lines)


def open_pilot(runs: Path, cfg, combos: list[str], repeats: int, changes: list[str], yes: bool, now, ask=None,
               new: bool = False) -> Path | None:
    """The folder of the pilot to run, after showing its cost and getting a yes. None if the answer was no. A pilot
    with the same models, limits, texts, tests and code is continued, or only shown again if it is finished, unless ``new``."""
    settings = {"combos": sorted(set(combos)), "repeats": repeats, "changes": sorted(set(changes)), "task": TASK_VERSION,
                "inputs": digest(sorted(set(changes))), "setups": {c: _setup(cfg, c) for c in sorted(set(combos))}}
    root = runs / ".pilot"
    same = [] if new else [p.parent for p in root.glob(f"*/{RECORD}") if {k: _record(p.parent).get(k) for k in settings} == settings]
    folder = max(same, key=lambda f: _record(f)["created"], default=None)
    if folder and not any(_outstanding(folder).values()):
        print(f"Pilot {folder.name} is finished; --new starts another", file=sys.stderr, flush=True)
        return folder
    if folder:
        title, order = f"Continuing pilot {folder.name}", _record(folder)["order"]
    else:
        day = now.strftime("%Y-%m-%d")
        folder = next(f for n in range(1, 1000) if not (f := root / f"{day}-{n}").exists())
        seed = random.randrange(2 ** 32)
        order = [[cr, combo] for cr in settings["changes"] for combo in settings["combos"] for _ in range(repeats)]
        random.Random(seed).shuffle(order)
        settings.update(seed=seed, order=order, created=now.isoformat())
        title = f"New pilot {folder.name}"
    need = _outstanding(folder) if (folder / RECORD).is_file() else Counter(tuple(s) for s in order)
    left = {c: sum(n for (_, combo), n in need.items() if combo == c) for c in settings["combos"]}
    print(_describe(runs, cfg, order, title, left), file=sys.stderr, flush=True)
    if not yes and not (ask or _ask)("Start these paid sessions? [y/N] "):
        return None
    if "order" in settings:
        folder.mkdir(parents=True)
        (folder / RECORD).write_text(json.dumps(settings, indent=2) + "\n")
    return folder


def _attempt(ctx: PilotContext, cr: str) -> None:
    """One session and its judgement, saved in result.json. Raises StepCrashed when a fault made it say nothing."""
    entry = ctx.step(cr)
    ctx.containers.ensure_run(ctx.run_id)
    steps.maintain(ctx, cr, PilotPolicy())  # a failing scorer raises here: the session is kept and measured again
    entry["status"] = "done"
    ctx.save()
    steps.record_served(ctx)
    meta, hidden = ctx.meta(), json.loads((ctx.run_dir / f"footprint-{cr}.json").read_text())["hidden"]
    fault = entry["loop"].get("crash_reason") or "no reason recorded" if entry["outcome"] == "crashed" else \
        f"served by the wrong provider: {meta['served_mismatch']}" if meta.get("served_mismatch") else None
    if not hidden.get("app_fault"):
        try:
            check_results(hidden, inventory(yaml.safe_load(CONFIG.read_text()), CRS[:CRS.index(cr) + 1]))
        except (ValueError, KeyError) as e:
            raise ScorerUnavailable(f"the hidden tests for {cr} are not complete: {e}. {steps.WAY_OUT}") from e
    passed = entry["outcome"] == "done" and bool(hidden["ok"]) and hidden["passed"] == hidden["total"]
    pipeline.atomic_write(ctx.run_dir / RESULT, json.dumps({
        "lost": bool(fault), "passed": passed and not fault, "fault": fault, "outcome": entry["outcome"],
        "failed": hidden["failed"], "blocked": hidden.get("blocked", []), "startup_error": hidden.get("startup_error"),
        **{k: meta["maintainer"][cr][k] for k in ("cost_usd", "minutes")}, "served_by": meta["served_by"].get(cr)}, indent=2))
    ctx.containers.teardown_run(ctx.run_id)
    if fault:
        raise pipeline.StepCrashed(f"{cr} attempt lost: {fault}")


@contextmanager
def locked(folder: Path):
    """Two terminals must not both pay for the same attempt."""
    with open(folder / RECORD) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BatchError(f"pilot {folder.name} is already running") from None
        yield


def run_pilot(folder: Path, cfg, containers_for, score_fn, progress) -> None:
    with locked(folder):
        _run_all(folder, cfg, containers_for, score_fn, progress)


def _run_all(folder: Path, cfg, containers_for, score_fn, progress) -> None:
    """Every attempt still missing, one at a time in the saved order. Stops at the first fault, so that nothing more is
    paid for; the same call later repeats the lost attempt."""
    _outstanding(folder)
    order, started = [tuple(s) for s in _record(folder)["order"]], {}
    for i, (cr, combo) in enumerate(order, 1):
        started[cr, combo] = started.get((cr, combo), 0) + 1
        results, _, unfinished = _attempts(folder, cr, combo)
        if len(results) >= started[cr, combo]:
            continue
        run_dir = unfinished or folder / cr / combo / str(len(_run_dirs(folder / cr / combo)) + 1)
        if not (run_dir / "state.json").is_file():
            prepare(run_dir, combo, cr)
        progress(f"pilot session {i} of {len(order)} ({cr})")
        _attempt(PilotContext(run_dir, combo, int(run_dir.name), cfg, containers_for(combo), score_fn=score_fn), cr)
        progress(f"pilot session {i} of {len(order)} finished")
