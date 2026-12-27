"""One offline container per snapshot, fresh app and interpreter per probe."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from probes import FAULTS

STORAGE = ("lost_rooms", "lost_bookings")
SNAPSHOT, PROBE = "/snapshot", "/probe"  # where the scorer mounts the project and this folder


TIME_LIMIT_S = 120


def _unloadable(proc):
    """Why pytest could not load the project's tests, or None if something else stopped it."""
    text = (proc.stdout + proc.stderr).decode(errors="replace")
    if (proc.returncode == 2 and "during collection" in text) or (
            proc.returncode == 4 and "while loading conftest" in text):
        return text.strip()[-400:]
    return None


def no_tests_ran(why):
    return {"calls": 0, "errors": [], "caught": [], "failed_calls": [], "seen": [], "db": [], "db_tests": {}, "broken": why}


def run(py, fault, db_fault=""):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(SNAPSHOT, root / "app")
        if (root / "app/run.sh").is_file():
            (root / "app/run.sh").chmod(0o755)  # runs saved by an older kit lost this bit, and tests start the server
        audit = root / "audit.json"
        db_audit = root / "db-audit"
        env = dict(os.environ, FG_AUDIT=str(audit), FG_FAULT=fault, PYTHONPATH=PROBE,
                   FG_DB_AUDIT=str(db_audit), FG_DB_FAULT=db_fault, FG_APP_ROOT=str((root / "app").resolve()),
                   HOME=tmp, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                   PATH=f"{py.parent}:{os.environ['PATH']}")
        control = fault == "control" and not db_fault  # the project as it is: what goes wrong here is its own
        try:
            proc = subprocess.run([py, "-m", "pytest", "-q", "-p", "probes", "-p", "no:cacheprovider"],
                                  cwd=root / "app", env=env, capture_output=True, timeout=TIME_LIMIT_S)
        except subprocess.TimeoutExpired:
            if not control:
                raise
            return no_tests_ran(f"the tests did not finish in {TIME_LIMIT_S} seconds")
        if proc.returncode == 5:
            return None
        # Data lost at the database can also stop the project from loading: it may open its file while being imported.
        if (control or db_fault) and _unloadable(proc):
            return no_tests_ran(_unloadable(proc))
        if not audit.exists() or proc.returncode not in (0, 1):
            raise RuntimeError(str((proc.stdout + proc.stderr)[-800:]))
        result = json.loads(audit.read_text())
        if proc.returncode and not (result["errors"] or result["caught"]):
            raise RuntimeError("unexpected pytest failure")
        met = {}
        for line in db_audit.read_text().splitlines() if db_audit.exists() else []:
            entry = json.loads(line)
            met.setdefault(entry["event"], set()).add(entry["test"])
        result["db"], result["db_tests"] = sorted(met), {event: sorted(tests) for event, tests in met.items()}
        return result


def storage_outcome(py, fault, clean):
    """The same data loss injected at the database, for tests that restart without the FastAPI app."""
    db = set(clean["db"])
    if fault not in db:
        # Every database opening was seen and none after a restart found this data: no test checks that it survives.
        # Otherwise (another kind of storage, tables or openings we cannot read) nothing was measured.
        return "unexercised" if "used" in db and not db & {"opaque", "unknown"} else "unmeasured"
    trial = run(py, "control", fault)
    if trial and "broken" in trial:
        return "unmeasured"  # the app cannot even load without this data, so no test had a chance to notice the loss
    if not trial or fault not in trial["db"]:
        raise RuntimeError(f"inconsistent execution: {fault} (database)")
    failed = set(trial["errors"]) - set(clean["errors"])
    if len(failed) > clean["calls"] / 2:
        return "unmeasured"  # the app reopens its database all the time, so the fault broke far more than restarts
    checks = failed & set(trial["failed_calls"])  # a test that only fails while it is being prepared checked nothing itself
    if checks & set(trial["db_tests"][fault]):
        return "caught"
    return "unmeasured" if checks else "survived"  # other tests failed too, and nothing links them to the lost data


def main(stage):
    py = Path("/tmp/venv/bin/python")
    impossible = os.environ.get("FG_REQUIREMENTS_BROKEN")  # PyPI has nothing that meets the project's requirements
    if not impossible:
        subprocess.run(["uv", "venv", "-q", py.parents[1]], check=True)
        subprocess.run(["uv", "pip", "install", "-q", "--python", py, "-r", f"{SNAPSHOT}/requirements.txt",
                        "pytest", "httpx"], check=True)
    faults = list(FAULTS[stage])
    if stage == "CR5":
        faults += [f for k, names in FAULTS.items() if k != stage for f in names]
    clean = no_tests_ran("the requirements cannot be installed") if impossible else run(py, "control")
    result = {}
    for fault in faults:
        if not clean or not clean["calls"] or len(clean["errors"]) >= clean["calls"]:
            result[fault] = "baseline_failed"
        elif fault not in clean["seen"]:
            # The probe only sees HTTP responses, so a rule tested directly in Python was not measured here.
            result[fault] = storage_outcome(py, fault, clean) if fault in STORAGE else "unmeasured"
        else:
            trial = run(py, fault)
            if not trial or fault not in trial["seen"] or trial["calls"] != clean["calls"]:
                raise RuntimeError(f"inconsistent execution: {fault}")
            control_failures = set(clean["errors"])
            if set(trial["errors"]) - control_failures:
                raise RuntimeError(f"unrelated failure: {fault}")
            detected = set(trial["caught"]) - control_failures
            result[fault] = "caught" if detected else "survived"
            if fault in STORAGE and not detected and storage_outcome(py, fault, clean) == "caught":
                result[fault] = "caught"
    return {"outcomes": result, "calls": clean["calls"] if clean else 0, "features": FAULTS[stage],
            "errors": len(clean["errors"]) if clean else 0,
            **({"broken": clean["broken"]} if clean and "broken" in clean else {})}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1])))
