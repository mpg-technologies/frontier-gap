"""Start an app under test and run the hidden tests against it over HTTP."""
from __future__ import annotations

import json
import shutil
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

import httpx

from fg import PRIVATE, ROOT, sandbox
from fg.changes import needs_previous

HIDDEN_TESTS = PRIVATE / "hidden_tests"
VENV = ".fg-venv"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Agent code is untrusted: it gets only these variables from the operator's environment, never keys or tokens.
PASSTHROUGH = ("HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "TZ", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
               "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_OFFLINE", "UV_NO_BUILD",
               "UV_OVERRIDE")


def safe_env(extra: dict | None = None) -> dict:
    env = {k: os.environ[k] for k in PASSTHROUGH if k in os.environ}
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    if sandbox.active():
        env["HOME"] = sandbox.HOME
    return {**env, **(extra or {})}


def app_env(app_dir: Path, port: int, env: dict) -> dict:
    venv = Path(app_dir) / VENV
    return safe_env({**env, "PORT": str(port), "VIRTUAL_ENV": str(venv),
                     "PATH": f"{venv / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}"})


def _uv(*args: str, env: dict | None = None) -> None:
    """uv for the app, with its error text kept in the exception."""
    subprocess.run(["uv", *args], check=True, env=safe_env(env), stderr=subprocess.PIPE, text=True,
                   cwd=sandbox.cwd(), **sandbox.as_agent())


def ensure_venv(app_dir: Path, env: dict | None = None) -> Path:
    """Create <app_dir>/.fg-venv with the app's requirements (once). ``env``: more variables for uv."""
    venv = app_dir / VENV
    py = venv / "bin" / "python"
    if not py.exists():
        _uv("venv", "--quiet", "--python", "3.12", str(venv), env=env)
        req = app_dir / "requirements.txt"
        if req.exists():
            _uv("pip", "install", "--quiet", "--python", str(py), "-r", str(req), env=env)
    return venv


PYPI = ("pypi.org", "files.pythonhosted.org")


def _install_fault(e: subprocess.CalledProcessError) -> bool:
    """Whether an install failed because PyPI could not be reached, not because of what the project asks for."""
    text = e.stderr or ""
    return "network was disabled" in text or ("Failed to fetch" in text and any(h in text for h in PYPI))


def unsatisfiable(text: str) -> bool:
    """Whether an install failed because of what the project asks for. False when that is not certain: a package
    without a prebuilt wheel, for example, may have worked where the project was written."""
    if "network was disabled" in text or "Failed to fetch" in text or "wheel" in text or "source distribution" in text:
        return False
    return any(s in text for s in ("No solution found", "Couldn't parse requirement", "File not found"))


def start_app(app_dir: Path, port: int, env: dict, log_path: Path) -> subprocess.Popen:
    log = open(log_path, "ab")
    return subprocess.Popen(["bash", "run.sh"], cwd=app_dir, env=app_env(app_dir, port, env), stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True, **sandbox.as_agent())


def stop_app(proc: subprocess.Popen) -> None:
    """Stop the whole process group, even when run.sh itself has already exited (backgrounded servers)."""
    stop_app_pid(proc.pid)
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        pass


def _only_zombies(pid: int) -> bool:
    """On Linux a stopped service can remain visible until its parent reaps it."""
    proc = Path("/proc")
    if not (proc / "self/stat").exists():
        return False
    found = False
    for stat in proc.glob("[0-9]*/stat"):
        try:
            state, _, group = stat.read_text().rsplit(")", 1)[1].split()[:3]
        except FileNotFoundError:
            continue
        except (OSError, ValueError, IndexError):
            return False
        if group == str(pid):
            if state != "Z":
                return False
            found = True
    return found


def stop_app_pid(pid: int) -> None:
    """Stop a process group started by start_app (its leader's pid is the group id): TERM, then KILL."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(50):
            try:
                os.killpg(pid, 0)
                if _only_zombies(pid):
                    return
            except (ProcessLookupError, PermissionError):  # gone, or only an unreaped zombie leader is left
                return
            time.sleep(0.1)


def wait_healthy(proc: subprocess.Popen, port: int, timeout_s: float = 20) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            if httpx.post(f"http://127.0.0.1:{port}/_test/reset", headers={"X-User": "fg"}, timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    return False


def _tail(path: Path, n: int = 2000) -> str:
    try:
        return path.read_bytes()[-n:].decode(errors="replace")
    except OSError:
        return ""


@contextmanager
def staged(app_dir: Path):
    """A private copy of the app in a fresh temp dir, its venv built there. The scorer's bind mount from macOS is
    case-insensitive, so file lookups on it differ from the agent's Linux sandbox (tzdata accepted 'Europe/london');
    the container's own filesystem matches the sandbox. The app dir itself is left untouched."""
    tmp = Path(tempfile.mkdtemp(prefix="fg-app-"))
    try:
        copy = tmp / "app"
        shutil.copytree(app_dir, copy, symlinks=True, ignore=shutil.ignore_patterns(VENV, ".git", "__pycache__"))
        sandbox.give(tmp)
        yield copy
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_hidden_tests(app_dir: Path, crs: list[str] | None = None, tests_dir: Path = HIDDEN_TESTS,
                     timeout_s: int = 600, extra_env: dict | None = None, previous: Path | None = None) -> dict:
    """One bad start or hang could be the machine's doing, so it is tried again on a fresh copy; the second result stands.

    ``infrastructure``: the scorer failed, so nothing was measured. ``app_fault``: the app cannot be installed or
    started, which is a result. Neither, with a startup_error: nobody can say, so it must not become a score.

    ``previous``: the project before the newest change, for checks that open a database it wrote. ``blocked`` names
    the failed checks for which it could not write one."""
    if needs_previous(crs or []) and not previous:
        raise ValueError(f"the checks of {crs[-1]} need the project before that change (--previous)")
    for _ in range(2):
        with staged(Path(app_dir).resolve()) as local, \
                (staged(Path(previous).resolve()) if previous else nullcontext()) as before:
            result = _run_hidden_tests(local, crs, tests_dir, timeout_s, extra_env, before)
        if not (result["app_fault"] or result["timed_out"]):
            break
    return result


def _run_hidden_tests(app_dir: Path, crs: list[str] | None, tests_dir: Path, timeout_s: int,
                      extra_env: dict | None, previous: Path | None = None) -> dict:
    tests_dir, crs = Path(tests_dir).resolve(), crs or []
    result = {"ok": False, "startup_error": None, "pytest_tail": "", "total": 0, "passed": 0, "by_tag": {}, "failed": [], "failed_tags": {}, "blocked": [],
              "infrastructure": False, "app_fault": False, "timed_out": False}
    tmp = Path(tempfile.mkdtemp(prefix="fg-run-"))  # the scorer's own; the app gets only the open log
    data_dir = sandbox.scratch("fg-data-")
    log, pidfile, results = tmp / "app.log", tmp / "app.pid", tmp / "results.json"
    env = {"FG_CRS": ",".join(crs), "FG_DB_PATH": str(data_dir / "app.db"), **(extra_env or {})}
    port = free_port()
    try:
        ensure_venv(app_dir)
    except subprocess.CalledProcessError as e:
        result["startup_error"] = f"dependency install failed: {(e.stderr or str(e))[-1500:]}"
        result["infrastructure"] = _install_fault(e)
        result["app_fault"] = not result["infrastructure"] and unsatisfiable(e.stderr or "")
        return result
    proc = start_app(app_dir, port, env, log)
    try:
        pidfile.write_text(str(proc.pid))
        if not wait_healthy(proc, port):
            result["startup_error"] = "app did not become healthy (POST /_test/reset)\n" + _tail(log)
            result["app_fault"] = True
            return result
        test_env = {**os.environ, **env, "FG_BASE_URL": f"http://127.0.0.1:{port}", "FG_PORT": str(port),
                    "FG_APP_DIR": str(app_dir), "FG_APP_PIDFILE": str(pidfile), "FG_APP_LOG": str(log),
                    "FG_RESULTS": str(results), "PYTHONPATH": str(ROOT)}
        if previous:
            fault = _install_previous(previous, result)
            if result["startup_error"]:
                return result
            test_env.update(FG_PREVIOUS_DIR=str(previous), FG_PREVIOUS_CRS=",".join(crs[:-1]), FG_PREVIOUS_BROKEN=fault)
        try:
            run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "fg.tagplugin", "-p", "no:cacheprovider",
                            "--rootdir", str(tests_dir), str(tests_dir)],
                           env=test_env, cwd=tests_dir, timeout=timeout_s, capture_output=True, text=True)
            result["pytest_tail"] = (run.stdout + run.stderr)[-3000:]
            if run.returncode not in (0, 1):
                result["startup_error"] = f"hidden pytest exited {run.returncode}"
                result["infrastructure"] = True
        except subprocess.TimeoutExpired:
            result["timed_out"] = True
        data = json.loads(results.read_text()) if results.exists() else {}
    finally:
        # A restart during the tests may have replaced the process; stop whatever the pidfile names too.
        stop_app(proc)
        _kill_pidfile(pidfile, proc.pid)
    _summarise(data, result)
    if result["startup_error"] is None and result["total"] == 0:
        result["startup_error"] = (f"hidden tests timed out after {timeout_s}s before any was collected"
                                   if result["timed_out"] else "no hidden tests ran (see pytest_tail)")
        result["infrastructure"] = True
    result["ok"] = result["startup_error"] is None
    return result


def _install_previous(app_dir: Path, result: dict) -> str:
    """Install the version before the newest change; returns why that is impossible, or nothing. When only the scorer
    may be to blame, the result says so instead: a check must not fail for it."""
    if os.environ.get("FG_PREVIOUS_BROKEN"):  # found out while the packages were downloaded
        return os.environ["FG_PREVIOUS_BROKEN"]
    cache = os.environ.get("FG_PREVIOUS_CACHE")
    try:
        ensure_venv(app_dir, {"UV_CACHE_DIR": cache} if cache else None)
    except subprocess.CalledProcessError as e:
        text = (e.stderr or str(e))[-1500:]
        if not _install_fault(e) and unsatisfiable(e.stderr or ""):
            return f"dependency install failed: {text}"
        result["startup_error"] = f"dependency install of the previous version failed: {text}"
        result["infrastructure"] = _install_fault(e)
    return ""


def _kill_pidfile(pidfile: Path, known: int) -> None:
    try:
        pid = int(pidfile.read_text())
    except (OSError, ValueError):
        return
    if pid != known:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _summarise(data: dict, result: dict) -> None:
    """Count the outcomes. The suite takes seconds and has minutes, so when it runs out of time the app stopped answering:
    what it never answered failed. Without a time-out, a test that did not run is the scorer's fault."""
    for nodeid, entry in data.items():
        if entry["outcome"] == "collected" and not result.get("timed_out"):
            result["startup_error"] = "incomplete hidden test execution"
            result["infrastructure"] = True
            continue
        if entry["outcome"] == "skipped":
            continue
        ok = entry["outcome"] == "passed"
        result["total"] += 1
        result["passed"] += ok
        if not ok:
            result["failed"].append(nodeid)
            result["failed_tags"][nodeid] = entry["tags"]
            if entry.get("blocked"):
                result["blocked"].append(nodeid)
        for tag in entry["tags"]:
            t = result["by_tag"].setdefault(tag, {"passed": 0, "total": 0})
            t["total"] += 1
            t["passed"] += ok
