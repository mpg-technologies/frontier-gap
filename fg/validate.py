"""Prove the hidden tests are sound: the reference passes every stage, and every mutant fails at least one test."""
from __future__ import annotations

import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from fg import PRIVATE
from fg.changes import HARD, needs_previous, stages
from fg.runner import VENV, ensure_venv, run_hidden_tests

REFERENCE = PRIVATE / "reference"
MUTANTS = PRIVATE / "mutants" / "mutants.yaml"
EQUIVALENTS = PRIVATE / "mutants" / "equivalents.yaml"
LATER = PRIVATE / "stages"  # one folder per hard change: whole files laid over the stage before it


def reference_at(crs: list[str], dest: Path) -> Path:
    """The reference after these changes, without any file or code of a later one."""
    shutil.copytree(REFERENCE, dest, ignore=shutil.ignore_patterns(VENV, "__pycache__"))
    for cr in crs:
        if cr in HARD:
            shutil.copytree(LATER / cr, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    return dest


class MutantError(ValueError):
    pass


def apply_mutant(ref_dir: Path, mutant: dict, work: Path) -> Path:
    """Copy the reference to `work` and apply one exact, single-occurrence replacement."""
    shutil.copytree(ref_dir, work, ignore=shutil.ignore_patterns(VENV, "__pycache__"))
    if (ref_dir / VENV).exists():
        (work / VENV).symlink_to((ref_dir / VENV).resolve())
    target = work / mutant["file"]
    text = target.read_text()
    count = text.count(mutant["old"])
    if count != 1:
        raise MutantError(f"mutant {mutant['name']}: old text found {count} times in {mutant['file']}")
    target.write_text(text.replace(mutant["old"], mutant["new"]))
    return work


def _crs(stage: str) -> list[str]:
    return [c for c in stage.split(",") if c]


def validate(workers: int = 12) -> dict:
    ensure_venv(REFERENCE)
    mutants = yaml.safe_load(MUTANTS.read_text())
    equivalents = yaml.safe_load(EQUIVALENTS.read_text())
    tmp = Path(tempfile.mkdtemp(prefix="fg-validate-"))
    trees = {}
    for crs in stages():
        tree = trees[",".join(crs)] = reference_at(crs, tmp / f"reference-{len(crs)}")
        (tree / VENV).symlink_to((REFERENCE / VENV).resolve())  # every stage uses the same packages

    def run(app: Path, stage: str) -> dict:
        crs = _crs(stage)
        return run_hidden_tests(app, crs, previous=trees[",".join(crs[:-1])] if needs_previous(crs) else None)

    def reference(stage: str) -> dict:
        r = run(trees[stage], stage)
        return {"stage": stage or "base", "ok": r["ok"] and r["passed"] == r["total"], "passed": r["passed"],
                "total": r["total"], "failed": r["failed"], "error": r["startup_error"]}

    def mutant(m: dict) -> dict:
        app = apply_mutant(trees[m.get("stage", "")], m, tmp / m["name"])
        r = run(app, m.get("stage", ""))
        killed = r["ok"] and r["passed"] < r["total"]
        return {"name": m["name"], "stage": m.get("stage") or "base", "killed": killed,
                "killed_by": r["failed"][:3], "error": r["startup_error"]}

    def equivalent(m: dict) -> dict:
        app = apply_mutant(trees[m.get("stage", "")], m, tmp / f"eq-{m['name']}")
        r = run(app, m.get("stage", ""))
        return {"name": m["name"], "stage": m.get("stage") or "base", "ok": r["ok"] and r["passed"] == r["total"],
                "passed": r["passed"], "total": r["total"], "failed": r["failed"][:3], "error": r["startup_error"]}

    with ThreadPoolExecutor(workers) as pool:
        refs = list(pool.map(reference, trees))
        muts = list(pool.map(mutant, mutants))
        eqs = list(pool.map(equivalent, equivalents))
    shutil.rmtree(tmp, ignore_errors=True)
    ok = all(r["ok"] for r in refs) and all(m["killed"] for m in muts) and all(e["ok"] for e in eqs)
    return {"ok": ok, "reference": refs, "mutants": muts, "equivalents": eqs}


def format_report(result: dict) -> str:
    lines = ["Reference:"]
    lines += [f"  {'PASS' if r['ok'] else 'FAIL'} {r['stage']:<26} {r['passed']}/{r['total']}"
              + (f"  {r['error'] or r['failed'][:3]}" if not r["ok"] else "") for r in result["reference"]]
    lines.append("Mutants:")
    for m in result["mutants"]:
        detail = ", ".join(t.split("::")[-1] for t in m["killed_by"]) if m["killed"] else (m["error"] or "SURVIVED")
        lines.append(f"  {'killed  ' if m['killed'] else 'SURVIVED'} {m['name']:<32} [{m['stage']}] {detail}")
    lines.append("Contract-correct variants (must pass):")
    lines += [f"  {'PASS' if e['ok'] else 'FAIL'} {e['name']:<32} [{e['stage']}] {e['passed']}/{e['total']}"
              + ("" if e["ok"] else f"  {e['error'] or e['failed']}") for e in result["equivalents"]]
    lines.append("OK" if result["ok"] else "NOT OK")
    return "\n".join(lines)
