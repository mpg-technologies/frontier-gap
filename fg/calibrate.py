"""Check the scorer itself: projects whose results are known must score exactly that, in the images real runs use.

Run before paid runs and after any change to the kit. No model is called.
"""
import importlib.util
import json
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from fg import PRIVATE, ROOT, kit_file
from fg.changes import CRS, needs_previous
from fg.eval.scorer import ISOLATED, _podman
from fg.evidence import PROBE
from fg.harness.images import image_tag
from fg.run_artifacts import PACKAGES
from fg.validate import reference_at

CASES = PRIVATE / "calibration"
MIDDLEWARE = '''

@app.middleware("http")
async def passthrough(request, call_next):
    return await call_next(request)
'''


# Submitted code must not reach the scorer: an app or test run that can enter /kit fails, and so does the check.
SEALED = '''

import os as _os
if _os.geteuid() == 0 or _os.access("/kit", _os.R_OK) or _os.access("/kit", _os.X_OK):
    raise RuntimeError("submitted code can reach the scorer's files")
'''


def build(case: dict, folder: Path) -> Path:
    """The reference after every change, plus one case's tests."""
    reference_at(CRS, folder)
    shutil.copy(kit_file(f"task/{PACKAGES}"), folder / "requirements.txt")  # also proves the image has every pinned version
    (folder / "tests").mkdir()
    for name in ("conftest.py", "helpers.py", *case["tests"]):
        shutil.copy(CASES / "tests" / name, folder / "tests" / name)
    if case.get("middleware"):
        with open(folder / "refapp/main.py", "a") as f:
            f.write(MIDDLEWARE)
    if case.get("broken"):
        with open(folder / "refapp/main.py", "a") as f:
            f.write('\n\nraise RuntimeError("broken on purpose")\n')
    if case.get("sealed"):
        with open(folder / "refapp/main.py", "a") as f:
            f.write(SEALED)
    return folder


def _run(connection, app: Path, mounts: list[str], command: list[str], options=(), ok=(0,)) -> dict:
    volumes = [x for m in (f"{app.resolve()}:/snapshot:ro", *mounts) for x in ("-v", m)]
    proc = subprocess.run([*_podman(connection), "run", "--rm", "--network", "none", "--memory", "2g", "--cpus", "2",
                           *options, *volumes, image_tag("evidence"), *command], capture_output=True, text=True, timeout=1200)
    if proc.returncode not in ok:
        raise RuntimeError(proc.stderr[-600:] or f"exit {proc.returncode}")
    return json.loads(proc.stdout)


KIT_MOUNTS = [f"{ROOT}/fg:/kit/fg:ro", f"{ROOT}/kit:/kit/kit:ro"]


def faults() -> list[str]:
    """Every fault the probe injects."""
    spec = importlib.util.spec_from_file_location("fg_probes", PROBE / "probes.py")
    probes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probes)
    return [name for names in probes.FAULTS.values() for name in names]


def evidence_problem(result: dict, expect: dict, other: str = "caught") -> str | None:
    """What differs from the known outcomes. ``other``: what every fault not named in ``expect`` must be."""
    seen, known = result["outcomes"], set(faults())
    problems = [*(f"{k} is {v}, expected {expect.get(k, other)}" for k, v in sorted(seen.items()) if v != expect.get(k, other)),
                *(f"{k} not reported" for k in sorted(known - set(seen))),
                *(f"{k} is not a known fault" for k in sorted(set(seen) - known))]
    return ", ".join(problems) or None


def mutation_problem(results: list[dict]) -> str | None:
    if any(r["score"] is None for r in results):
        return f"not measured: {results[0]['reason']}"
    kept = [sorted((s["where"], s["line"], s["kind"]) for s in r["survivors"]) for r in results]
    if any(k != kept[0] for k in kept):
        return f"differs between repeats: {[r['score'] for r in results]}"
    return None


def calibrate(connection: str | None = None, jobs: int = 4) -> int:
    cases = yaml.safe_load((CASES / "cases.yaml").read_text())
    (ROOT / "runs").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "runs", prefix=".calibrate-") as tmp:
        def evidence(name):
            case = cases["evidence"][name]
            result = _run(connection, build(case, Path(tmp) / name), [f"{PROBE}:/probe:ro"],
                          ["python", "/probe/worker.py", CRS[-1]])
            return evidence_problem(result, case.get("expect") or {}, case.get("expect_all", "caught"))

        def mutation(_):
            app = build(cases["mutation"], Path(tmp) / "mutation")
            return mutation_problem([_run(connection, app, KIT_MOUNTS, ["python", "-m", "fg", "mutation", "/snapshot"],
                                          ISOLATED)
                                     for _ in range(cases["mutation"]["repeats"])])

        def acceptance(_):
            previous, options = [], []
            if needs_previous(CRS):
                before = reference_at(CRS[:-1], Path(tmp) / "before")
                shutil.copy(kit_file(f"task/{PACKAGES}"), before / "requirements.txt")
                previous, options = [f"{before.resolve()}:/previous:ro"], ["--previous", "/previous"]
            r = _run(connection, build(cases["mutation"], Path(tmp) / "acceptance"),
                     [*KIT_MOUNTS, f"{PRIVATE}/hidden_tests:/kit/hidden:ro", *previous],
                     ["python", "-m", "fg", "test", "/snapshot", "--tests", "/kit/hidden", "--crs", ",".join(CRS), *options],
                     ISOLATED)
            return None if r["total"] and r["passed"] == r["total"] else \
                f"the correct app passes {r['passed']}/{r['total']}: {', '.join(r['failed'][:5]) or r.get('startup_error')}"

        def broken(_):
            r = _run(connection, build({**cases["mutation"], "sealed": False, "broken": True}, Path(tmp) / "broken"),
                     [*KIT_MOUNTS, f"{PRIVATE}/hidden_tests:/kit/hidden:ro"],
                     ["python", "-m", "fg", "test", "/snapshot", "--tests", "/kit/hidden"], ISOLATED, ok=(0, 1))
            return None if r["app_fault"] else f"an app that cannot start is reported as: {r.get('startup_error') or 'working'}"

        def check(job):
            label, fn, arg = job
            try:
                return label, fn(arg)
            except Exception as exc:  # a broken scorer is what this command is for: report it, check the rest
                return label, f"{type(exc).__name__}: {exc}"
        work = [("mutation testing is repeatable", mutation, None), ("hidden tests pass the correct app", acceptance, None),
                ("an app that cannot start is its own fault", broken, None),
                *((f"test evidence: {name}", evidence, name) for name in cases["evidence"])]
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(check, work))
    for label, problem in results:
        print(f"[{'FAIL' if problem else 'ok'}] {label}{f': {problem}' if problem else ''}", flush=True)
    return int(any(problem for _, problem in results))
