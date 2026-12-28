"""Collect test evidence from frozen tags, without mounting runs or credentials."""
import hashlib
import json
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fg import PRIVATE
from fg.changes import CRS, needs_previous
from fg.eval.scorer import ISOLATED, _podman
from fg.eval.steps import _export
from fg.harness.images import image_tag
from fg.packages import RequirementsUnsatisfiable, package_args
from fg.run_artifacts import package_pins, ACCEPTANCE_REPLAY, REPLAY_PENDING, SCORECARD, STAGE_EVIDENCE, TEST_EVIDENCE, scored_runs, require_scored, saved_artifact
from fg.validity import rejected

PROBE = PRIVATE / "effectiveness"
STAGES = ["agent-build", *CRS]


OUTCOMES = ("caught", "survived", "unexercised", "baseline_failed", "unmeasured")


def rate(results, names):
    """Percentage of faults caught among those the probe could measure; None if it could measure none."""
    if not names or any(results[n] not in OUTCOMES for n in names):
        raise ValueError("invalid evidence")
    measured = [n for n in names if results[n] != "unmeasured"]
    return 100 * sum(results[n] == "caught" for n in measured) / len(measured) if measured else None


def unmeasured(stages):
    """Faults the probe could not measure, by the stage that introduced them."""
    return sorted(n for stage in STAGES for n in stages[stage]["features"]
                  if stages[stage]["outcomes"][n] == "unmeasured")


def summarize(stages):
    if set(stages) != set(STAGES):
        raise ValueError("need a test snapshot of every stage")
    if len({(r["identity"]["probe"], r["identity"]["image"]) for r in stages.values()}) != 1:
        raise ValueError("inconsistent test environments")
    names = [n for stage in STAGES for n in stages[stage]["features"]]
    if len(names) != len(set(names)) or set(stages[CRS[-1]]["outcomes"]) != set(names):
        raise ValueError("fault inventory mismatch")

    def feature(stage):
        row = stages[stage]
        return rate(row["outcomes"], row["features"])
    earlier = [n for s in STAGES[:-1] for n in stages[s]["features"]]
    return {"common_faults": feature("agent-build"), "maintenance_tests": {c: feature(c) for c in CRS},
            "regression_tests": rate(stages[CRS[-1]]["outcomes"], earlier), "stages": stages}


def check_tags(root, stages):
    """Reject evidence from before a pipeline rewind when the workspace is available."""
    ws = root / "workspace"
    if not (ws / ".git").exists():
        return
    refs = subprocess.run(["git", "show-ref", "--tags"], cwd=ws, capture_output=True, text=True)
    tags = {ref: commit for commit, ref in (line.split() for line in refs.stdout.splitlines())}
    for stage in STAGES:
        if tags.get(f"refs/tags/{stage}") != stages[stage]["identity"]["commit"]:
            raise ValueError(f"stale test evidence for {stage}")


def measure(root, stage, image, digest, connection=None):
    ws = root / "workspace"
    ref = subprocess.check_output(["git", "rev-parse", f"refs/tags/{stage}^{{commit}}"], cwd=ws, text=True).strip()
    name = f"{stage}.json"
    cache = saved_artifact(root, STAGE_EVIDENCE, name)
    identity = {"commit": ref, "image": image, "probe": digest}
    if cache.exists():
        row = json.loads(cache.read_text())
        if row.get("identity") == identity:
            return row
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        _export(ws, ref, Path(tmp))
        try:
            packages = package_args(Path(tmp), image, connection, package_pins(root))
        except RequirementsUnsatisfiable:
            packages = ["-e", "FG_REQUIREMENTS_BROKEN=1"]
        cmd = [*_podman(connection), "run", "--rm", "--network", "none", "--memory", "2g", "--cpus", "2",
               "-v", f"{Path(tmp).resolve()}:/snapshot:ro", "-v", f"{PROBE}:/probe:ro", *packages, image, "python", "/probe/worker.py", stage]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=2400)
        if proc.returncode:
            raise RuntimeError(f"{root}/{stage}: {proc.stderr[-1200:]}")
        row = dict(json.loads(proc.stdout), identity=identity)
    cache = root / STAGE_EVIDENCE / name
    cache.parent.mkdir(exist_ok=True)
    cache.with_suffix(".tmp").write_text(json.dumps(row, indent=2))
    cache.with_suffix(".tmp").replace(cache)
    return row


def _image_id(connection):
    return subprocess.check_output([*_podman(connection), "image", "inspect", "--format", "{{.Id}}", image_tag("evidence")],
                                   text=True).strip()


def collect(root, connection=None):
    image = _image_id(connection)
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(PROBE.glob("*.py")))).hexdigest()
    data = summarize({s: measure(root, s, image, digest, connection) for s in STAGES})
    path = root / TEST_EVIDENCE
    path.with_suffix(".tmp").write_text(json.dumps(data, indent=2))
    path.with_suffix(".tmp").replace(path)
    return data


def _refresh(run_dir):
    """Replace a scorecard that is missing or says incomplete, now that its evidence is there."""
    from fg import scoring
    path = saved_artifact(run_dir, SCORECARD)
    if not path.is_file() or json.loads(path.read_text()).get("status") == "incomplete":
        card = json.dumps(scoring.score(run_dir), indent=2)
        (run_dir / SCORECARD).with_suffix(".tmp").write_text(card)
        (run_dir / SCORECARD).with_suffix(".tmp").replace(run_dir / SCORECARD)


def _passed_entry(run_dir):
    from fg import score
    path = run_dir / "card.json"
    return (json.loads(path.read_text()) if path.is_file() else score.score(run_dir))["entry_bar"]


def batch(root, jobs, acceptance=False, connection=None, name=None):
    from fg.batches import batch_of, finished_runs
    single = (root / "workspace").is_dir()
    if single:
        require_scored(root)
    roots = [root] if single else scored_runs(finished_runs(root))
    if name is not None:
        roots = [d for d in roots if batch_of(d) == name]
    # Choose before reading any result: a damaged run that does not count must not stop the others.
    if roots and not (roots := [d for d in roots if not rejected(d)]):
        print("every run was rejected in review.yaml, so there is nothing to measure")
        return 0
    if not single:
        roots = [d for d in roots if _passed_entry(d)]
    if name is not None:
        if not roots:
            print(f"no runs of batch {name} passed the entry bar, so there is nothing to measure")
            return 0
    if not roots:
        raise ValueError("no eligible runs")

    def attempt(d):
        try:
            data = replay(d, connection) if acceptance else collect(d, connection)
            if not acceptance:
                _refresh(d)
            print(d, {k: v for k, v in data.items() if k != "stages"}, flush=True)
            return True
        except Exception as exc:
            print(d, exc, flush=True)
            return False
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(attempt, roots))
    return int(not all(results))


def replay(root, connection=None):
    """Keep remeasured acceptance results separate from the original footprints."""
    ws = root / "workspace"
    pending = root / ACCEPTANCE_REPLAY / REPLAY_PENDING
    pending.parent.mkdir(exist_ok=True)
    pending.touch()
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in sorted((PRIVATE / "hidden_tests").glob("*.py")))).hexdigest()
    image = _image_id(connection)
    for i, cr in enumerate(CRS, 1):
        ref = subprocess.check_output(["git", "rev-parse", f"refs/tags/{cr}^{{commit}}"], cwd=ws, text=True).strip()
        name = f"{cr}.json"
        existing = saved_artifact(root, ACCEPTANCE_REPLAY, name)
        identity = {"commit": ref, "suite": digest, "image": image}
        before = CRS[i - 2] if needs_previous(CRS[:i]) else None
        if before:
            identity["previous"] = subprocess.check_output(["git", "rev-parse", f"refs/tags/{before}^{{commit}}"], cwd=ws,
                                                           text=True).strip()
        if existing.exists() and json.loads(existing.read_text()).get("identity") == identity:
            continue
        with tempfile.TemporaryDirectory(dir=root) as tmp, tempfile.TemporaryDirectory(dir=root) as old:
            _export(ws, ref, Path(tmp))
            if before:
                _export(ws, identity["previous"], Path(old))
            record = _replay_one(Path(tmp), i, image, connection, package_pins(root), f"{root}/{cr}",
                                 Path(old) if before else None)
        path = root / ACCEPTANCE_REPLAY / name
        path.with_suffix(".tmp").write_text(json.dumps(dict(record, identity=identity), indent=2))
        path.with_suffix(".tmp").replace(path)
    pending.unlink()
    return {"acceptance": "complete"}


def _replay_one(app, crs, image, connection, pins, where, previous=None):
    """The hidden tests' result for one snapshot. An app that does not start is a result; a scorer fault is not."""
    try:
        packages = package_args(app, image, connection, pins, tools=False)
    except RequirementsUnsatisfiable as exc:
        return {"ok": False, "app_fault": True, "infrastructure": False, "startup_error": f"dependency install failed: {exc}",
                "total": 0, "passed": 0, "by_tag": {}, "failed": [], "failed_tags": {}, "blocked": []}
    old = []
    if previous:
        old = ["-v", f"{previous.resolve()}:/previous:ro"]
        try:
            old += package_args(previous, image, connection, pins, tools=False, previous=True)
        except RequirementsUnsatisfiable as exc:
            old += ["-e", f"FG_PREVIOUS_BROKEN=dependency install failed: {str(exc)[-300:]}"]
    cmd = [*_podman(connection), "run", "--rm", "--network", "none", "--memory", "2g", "--cpus", "2",
           *ISOLATED, "-v", f"{app.resolve()}:/snapshot:ro",
           "-v", f"{Path(__file__).parent.resolve()}:/kit/fg:ro",
           "-v", f"{PRIVATE}/hidden_tests:/kit/hidden:ro", *packages, *old, image, "python", "-m", "fg", "test",
           "/snapshot", "--tests", "/kit/hidden", "--crs", ",".join(CRS[:crs]), *(["--previous", "/previous"] if previous else [])]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1500)  # two tries of the suite's own limit
    try:
        record = json.loads(proc.stdout) if proc.returncode in (0, 1) else None
    except ValueError:
        record = None
    if not record or not (record["ok"] or record["app_fault"]):
        raise RuntimeError(f"{where}: {(record or {}).get('startup_error') or proc.stderr[-900:]} {proc.stdout[:350]}")
    return record
