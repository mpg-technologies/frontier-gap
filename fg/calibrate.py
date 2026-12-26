"""Check the scorer itself: projects whose results are known must score exactly that, in the images real runs use.

Run before paid runs and after any change to the kit. No model is called.
"""
import json
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from fg import KIT, PRIVATE, ROOT
from fg.eval.scorer import _podman
from fg.evidence import PROBE
from fg.harness.images import image_tag
from fg.run_artifacts import PACKAGES
from fg.score import CRS

CASES = PRIVATE / "calibration"
MIDDLEWARE = '''

@app.middleware("http")
async def passthrough(request, call_next):
    return await call_next(request)
'''


def build(case: dict, folder: Path) -> Path:
    """The reference implementation plus one case's tests."""
    shutil.copytree(PRIVATE / "reference", folder, ignore=shutil.ignore_patterns(".fg-venv", "__pycache__"))
    shutil.copy(KIT / "task" / PACKAGES, folder / "requirements.txt")  # also proves the image has every pinned version
    (folder / "tests").mkdir()
    for name in ("conftest.py", "helpers.py", *case["tests"]):
        shutil.copy(CASES / "tests" / name, folder / "tests" / name)
    if case.get("middleware"):
        with open(folder / "refapp/main.py", "a") as f:
            f.write(MIDDLEWARE)
    return folder


def _run(connection, app: Path, mounts: list[str], command: list[str]) -> dict:
    volumes = [x for m in (f"{app.resolve()}:/snapshot:ro", *mounts) for x in ("-v", m)]
    proc = subprocess.run([*_podman(connection), "run", "--rm", "--network", "none", "--memory", "2g", "--cpus", "2",
                           *volumes, image_tag("evidence"), *command], capture_output=True, text=True, timeout=1200)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-600:] or f"exit {proc.returncode}")
    return json.loads(proc.stdout)


KIT_MOUNTS = [f"{ROOT}/fg:/kit/fg:ro", f"{ROOT}/kit:/kit/kit:ro"]


def evidence_problem(result: dict, expect: dict) -> str | None:
    wrong = {k: v for k, v in result["outcomes"].items() if v != expect.get(k, "caught")}
    missing = set(expect) - set(result["outcomes"])
    if wrong or missing:
        return ", ".join([*(f"{k} is {v}, expected {expect.get(k, 'caught')}" for k, v in sorted(wrong.items())),
                          *(f"{k} not reported" for k in sorted(missing))])
    return None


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
                          ["python", "/probe/worker.py", "CR5"])
            return evidence_problem(result, case.get("expect") or {})

        def mutation(_):
            app = build(cases["mutation"], Path(tmp) / "mutation")
            return mutation_problem([_run(connection, app, KIT_MOUNTS, ["python", "-m", "fg", "mutation", "/snapshot"])
                                     for _ in range(cases["mutation"]["repeats"])])

        def acceptance(_):
            r = _run(connection, build(cases["mutation"], Path(tmp) / "acceptance"),
                     [*KIT_MOUNTS, f"{PRIVATE}/hidden_tests:/hidden:ro"],
                     ["python", "-m", "fg", "test", "/snapshot", "--tests", "/hidden", "--crs", ",".join(CRS)])
            return None if r["total"] and r["passed"] == r["total"] else \
                f"the correct app passes {r['passed']}/{r['total']}: {', '.join(r['failed'][:5]) or r.get('startup_error')}"

        def check(job):
            label, fn, arg = job
            try:
                return label, fn(arg)
            except Exception as exc:  # a broken scorer is what this command is for: report it, check the rest
                return label, f"{type(exc).__name__}: {exc}"
        work = [("mutation testing is repeatable", mutation, None), ("hidden tests pass the correct app", acceptance, None),
                *((f"test evidence: {name}", evidence, name) for name in cases["evidence"])]
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(check, work))
    for label, problem in results:
        print(f"[{'FAIL' if problem else 'ok'}] {label}{f': {problem}' if problem else ''}", flush=True)
    return int(any(problem for _, problem in results))
