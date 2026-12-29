"""Batches: named sets of runs started together, so a combination can be repeated and compared with itself.

runs/.batches/<name>.json records what a batch set out to do; each run names its batch in state.json. Whether a batch
is finished is always worked out from its runs. Runs from before batches belong to the batch "earlier".
"""
import json
import string
import sys
from pathlib import Path
from statistics import mean

import yaml

from fg.run_artifacts import ACCEPTANCE_REPLAY, REPLAY_PENDING, SCORECARD, TASK_VERSION, OtherTask, require_current, saved_artifact
from fg.validity import invalid_reason, rejected

EARLIER = "earlier"


class BatchError(ValueError):
    pass


def _state(run_dir: Path) -> dict:
    path = Path(run_dir) / "state.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def batch_of(run_dir: Path) -> str:
    return _state(run_dir).get("batch") or EARLIER


def finished_runs(root: Path) -> list[Path]:
    """Every run under runs/ that has a card or says it is done: a finished run without a card must not go unnoticed."""
    done = {p.parent for p in root.glob("*/*/state.json") if _state(p.parent).get("done")}
    return sorted(done | {p.parent for p in root.glob("*/*/card.json")})


def _run_dirs(combo_dir: Path) -> list[Path]:
    return sorted((p for p in Path(combo_dir).glob("[0-9]*") if p.is_dir() and p.name.isdigit()), key=lambda p: int(p.name))


def progress(runs: Path, name: str, combo: str) -> tuple[int, list[Path]]:
    """(valid finished runs, unfinished run folders) of one combination in a batch. Invalid runs are in neither, so
    they get replaced; so is an unfinished run that a person rejected in review.yaml."""
    done, unfinished = 0, []
    for d in _run_dirs(runs / combo):
        if batch_of(d) != name or rejected(d):
            continue
        if not _state(d).get("done"):
            unfinished.append(d)
        elif invalid_reason(d) is None:
            done += 1
    return done, unfinished


def load(runs: Path) -> list[dict]:
    """Every recorded batch, oldest first."""
    found = [json.loads(p.read_text()) for p in (runs / ".batches").glob("*.json")]
    return sorted(found, key=lambda b: (b["created"], b["name"]))


def require_task(runs: Path, name: str) -> None:
    """Refuse to add runs to a batch of another task: its record and every run that ``progress``
    counts or resumes must be of the version in use."""
    batch = next((b for b in load(runs) if b["name"] == name), None)
    if batch and batch["task"] != TASK_VERSION:
        raise BatchError(f"batch {name} was started on task version {batch['task']}; the kit is now on {TASK_VERSION}. "
                         "Start a new batch with --new")
    for d in (d for combo in runs.glob("[!.]*") for d in _run_dirs(combo)):
        if batch_of(d) == name and not rejected(d) and not (_state(d).get("done") and invalid_reason(d)):
            try:
                require_current(d)
            except OtherTask as e:
                raise BatchError(f"batch {name}: {e}") from e


def missing(runs: Path, batch: dict) -> dict[str, int]:
    """How many runs each combination still needs."""
    return {c: max(0, batch["runs"] - progress(runs, batch["name"], c)[0]) for c in batch["combos"]}


def _needs_scoring(run_dir: Path) -> bool:
    card = saved_artifact(run_dir, SCORECARD)
    return (not card.is_file() or json.loads(card.read_text()).get("status") == "incomplete"
            or (run_dir / ACCEPTANCE_REPLAY / REPLAY_PENDING).exists())


def unscored(runs: Path, batch: dict) -> list[Path]:
    """Finished valid runs without a complete scorecard or replay. They need scoring again, which is free, not a new run."""
    return [d for c in batch["combos"] for d in _run_dirs(runs / c)
            if batch_of(d) == batch["name"] and _state(d).get("done") and invalid_reason(d) is None and _needs_scoring(d)]


def run_cost(meta: dict) -> float:
    """What a run cost in all: the tested model, the simulated user and the reviewer."""
    parts = [meta, *(meta.get("maintainer") or {}).values(), meta.get("reviewer"), meta.get("reviewer_final")]
    return (meta.get("simuser_cost_usd") or 0) + sum(p.get("cost_usd") or 0 for p in parts if isinstance(p, dict))


def _past_costs(combo_dir: Path) -> list[float]:
    return [run_cost(yaml.safe_load((d / "meta.yaml").read_text())) for d in _run_dirs(combo_dir)
            if _state(d).get("done") and invalid_reason(d) is None]


def describe(runs: Path, batch: dict) -> str:
    """The runs a batch still needs and what they should cost, from what saved runs cost."""
    need = missing(runs, batch)
    past = {c: _past_costs(runs / c) for c in need}
    everything = [x for d in runs.iterdir() if d.is_dir() and d.name[0] != "." for x in _past_costs(d)]
    lines, total, known = [f"Batch {batch['name']}: {batch['runs']} runs per combination"], 0.0, True
    for combo, n in need.items():
        line = f"  {combo}: {n} to run"
        if n:
            sample = past[combo] or everything
            if sample:
                total += n * mean(sample)
                line += f", about ${n * mean(sample):.2f}"
                line += "" if past[combo] else " (a guess: no saved runs of this one, so the average of all others)"
            else:
                known, line = False, line + ", cost unknown (no saved runs)"
        lines.append(line)
    lines.append(f"  Total: {sum(need.values())} runs, " + (f"about ${total:.2f} including GPT" if known else "cost unknown"))
    if n := len(unscored(runs, batch)):
        lines.append(f"  {n} finished {'run has' if n == 1 else 'runs have'} no score: scoring is repeated, at no cost")
    return "\n".join(lines)


def _next_name(batches: list[dict], day: str) -> str:
    taken = {b["name"] for b in batches}
    letters = string.ascii_lowercase
    return next(n for n in (f"{day}-{x}{y}" for x in ["", *letters] for y in letters) if n not in taken)


def _choose(runs: Path, known: set[str], combos: list[str], count: int | None, resume: str | None, new: bool,
            now, setups: dict | None = None) -> dict:
    batches = load(runs)
    if resume is not None:
        if combos or count or new:
            raise BatchError("--resume continues a batch as it was started: do not name combinations, runs or --new")
        # A batch whose runs are all done can be resumed too: that only repeats its scoring, at no cost.
        candidates = [b for b in batches if b["name"] == resume] if resume else \
            [b for b in batches if any(missing(runs, b).values()) or unscored(runs, b)] or batches
        if not candidates:
            raise BatchError(f"no batch named {resume}" if resume else "no batch to resume")
        batch = candidates[-1]
        if any(missing(runs, batch).values()):
            require_task(runs, batch["name"])
        if setups is not None and any(missing(runs, batch).values()):
            other = [c for c in batch["combos"] if (batch.get("setups") or {}).get(c) != setups.get(c)]
            if other:
                raise BatchError(f"batch {batch['name']} was started with another setup for {', '.join(other)} (harness, provider, "
                                 "reply limit or what follows a cut-off). Its runs could not be compared with new ones: start a "
                                 "new batch with --new")
        return batch
    if batches and any(missing(runs, batches[-1]).values()) and not new:
        last = batches[-1]
        left = ", ".join(f"{c}: {n} left" for c, n in missing(runs, last).items() if n)
        raise BatchError(f"batch {last['name']} is not finished ({left}).\n"
                         "  --resume  finish it, paying only for what is left\n"
                         "  --new     leave it and start a new batch")
    unknown = [c for c in combos if c not in known]
    if unknown:
        raise BatchError(f"unknown combination {', '.join(unknown)}; expected one of {', '.join(sorted(known))}")
    if not combos:
        raise BatchError("name at least one combination")
    count = 5 if count is None else count
    if count < 1:
        raise BatchError("--runs must be at least 1")
    return {"name": _next_name(batches, now.strftime("%Y-%m-%d")), "combos": list(dict.fromkeys(combos)),
            "runs": count, "task": TASK_VERSION, "created": now.isoformat(),
            **({"setups": {c: setups[c] for c in dict.fromkeys(combos)}} if setups else {})}


def open_batch(runs: Path, known: set[str], combos: list[str], count: int | None, resume: str | None, new: bool,
               yes: bool, now, ask=None, setups: dict | None = None) -> dict | None:
    """Pick or create the batch to run, after showing its cost and getting a yes. None if the answer was no. ``setups``:
    what each combination runs under now (fg.eval.setup); a batch is not finished under another."""
    runs.mkdir(parents=True, exist_ok=True)
    batch = _choose(runs, known, combos, count, resume, new, now, setups)
    print(describe(runs, batch), file=sys.stderr, flush=True)
    if not yes and any(missing(runs, batch).values()):
        ask = ask or _ask
        if not ask("Start these paid runs? [y/N] "):
            return None
    folder = runs / ".batches"
    folder.mkdir(exist_ok=True)
    (folder / f"{batch['name']}.json").write_text(json.dumps(batch, indent=2) + "\n")
    return batch


def _ask(question: str) -> bool:
    if not sys.stdin.isatty():
        raise BatchError("nobody to confirm the cost: pass --yes to accept it")
    print(question, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")
