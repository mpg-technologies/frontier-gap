"""One offline container per snapshot, fresh app and interpreter per probe."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from probes import FAULTS


def run(py, fault):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree("/snapshot", root / "app")
        audit = root / "audit.json"
        env = dict(os.environ, FG_AUDIT=str(audit), FG_FAULT=fault, PYTHONPATH="/probe",
                   HOME=tmp, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                   PATH=f"{py.parent}:{os.environ['PATH']}")
        proc = subprocess.run([py, "-m", "pytest", "-q", "-p", "probes", "-p", "no:cacheprovider"],
                              cwd=root / "app", env=env, capture_output=True, timeout=120)
        if proc.returncode == 5:
            return None
        if not audit.exists() or proc.returncode not in (0, 1):
            raise RuntimeError(str((proc.stdout + proc.stderr)[-800:]))
        result = json.loads(audit.read_text())
        if proc.returncode and not (result["errors"] or result["caught"]):
            raise RuntimeError("unexpected pytest failure")
        return result


def main(stage):
    py = Path("/tmp/venv/bin/python")
    subprocess.run(["uv", "venv", "-q", py.parents[1]], check=True)
    subprocess.run(["uv", "pip", "install", "-q", "--python", py, "-r", "/snapshot/requirements.txt",
                    "pytest", "httpx"], check=True)
    faults = list(FAULTS[stage])
    if stage == "CR5":
        faults += [f for k, names in FAULTS.items() if k != stage for f in names]
    clean = run(py, "control")
    result = {}
    for fault in faults:
        if not clean or not clean["calls"] or len(clean["errors"]) >= clean["calls"]:
            result[fault] = "baseline_failed"
        elif fault not in clean["seen"]:
            result[fault] = "unexercised"
        else:
            trial = run(py, fault)
            if not trial or fault not in trial["seen"] or trial["calls"] != clean["calls"]:
                raise RuntimeError(f"inconsistent execution: {fault}")
            control_failures = set(clean["errors"])
            if set(trial["errors"]) - control_failures:
                raise RuntimeError(f"unrelated failure: {fault}")
            detected = set(trial["caught"]) - control_failures
            result[fault] = "caught" if detected else "survived"
    return {"outcomes": result, "calls": clean["calls"] if clean else 0, "features": FAULTS[stage],
            "errors": len(clean["errors"]) if clean else 0}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1])))
