"""Run stage 1 scoring commands inside a throwaway Podman container (agent code never runs on the host)."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import fg
from fg import ROOT
from fg.run_artifacts import package_pins

CONTAINERFILE = fg.KIT / "containers" / "scorer" / "Containerfile"
LOCKFILE = ROOT / "uv.lock"
# Part of every image name. Not the kit version: a release must not force rebuilding images, because a rebuilt evidence
# image means remeasuring every saved run. The hash in the name already follows what an image is built from.
IMAGE_SERIES = "0.2.0"
PODMAN_ERRORS = {125: "podman could not run the container", 126: "the container command could not be invoked",
                 127: "the container command was not found"}


class ScorerUnavailable(Exception):
    """The scorer failed, not the build under test; the step is left resumable."""


def _analyser_pins(tools: dict | None = None) -> str:
    from fg.quality import TOOLS
    tools = TOOLS if tools is None else tools
    return " ".join(tools[k] for k in sorted(tools))


def _dependencies(lockfile: Path) -> bytes:
    """The lockfile without this kit's own version, which no image contains."""
    return re.sub(rb'(name = "frontier-gap"\nversion = )"[^"]*"', rb'\1"0.1.0"', Path(lockfile).read_bytes())


def scorer_image(containerfile: Path = CONTAINERFILE, lockfile: Path = LOCKFILE, tools: dict | None = None) -> str:
    """Tag = series + hash of everything the image is built from, so a stale image never matches."""
    h = hashlib.sha256()
    for part in (Path(containerfile).read_bytes(), _dependencies(lockfile), _analyser_pins(tools).encode()):
        h.update(hashlib.sha256(part).digest())
    return f"localhost/fg-scorer:{IMAGE_SERIES}-{h.hexdigest()[:12]}"


def _podman(connection: str | None) -> list[str]:
    return ["podman", *(["--connection", connection] if connection else [])]


# The scorer runs agent code (run.sh, the agent's own tests), so it sees only what scoring needs: the kit's code
# and kit folder, never the repo root (.env holds the OpenRouter key; runs/ holds other runs). /kit/.env is masked
# too, as a second guard; /kit is the image's own folder, so the mask works whether or not the host has a .env.
KIT_MOUNTS = ("fg", "kit")
# Submitted code runs as this user and cannot enter /kit (fg.sandbox), where the run folder and results are too.
ISOLATED = ["--security-opt", "no-new-privileges", "-e", "FG_AGENT_UID=1000"]
PINS = "/pins.txt"
_EGRESS = "http://egress:8888"
TESTS = "/kit/tests-kit"
_LOCAL = "localhost,127.0.0.1,::1"  # the hidden tests talk to the app here, never through the proxy
SCORE_PROXY_ENV = {"HTTP_PROXY": _EGRESS, "HTTPS_PROXY": _EGRESS, "NO_PROXY": _LOCAL,
                   "http_proxy": _EGRESS, "https_proxy": _EGRESS, "no_proxy": _LOCAL}


def _network_args(network: str | None) -> list[str]:
    """A run's score network (internal; only the egress proxy, so PyPI and nothing else) with the proxy env; no
    network at all outside a run (never the default network: no internet, no key proxy)."""
    if network is None:
        return ["--network", "none"]
    return ["--network", network, *(x for k, v in SCORE_PROXY_ENV.items() for x in ("-e", f"{k}={v}"))]


def tests_in_use() -> list[str]:
    """Podman options that make the container measure with the tests this process uses, wherever they are."""
    return ["-v", f"{fg.PRIVATE}:{TESTS}:ro", "-e", f"FG_PRIVATE_KIT={TESTS}"]


def podman_argv(fg_args: list[str], run_dir: Path, kit_root: Path, connection: str | None,
                name: str | None = None, network: str | None = None, out: Path | None = None) -> list[str]:
    """The run folder is read-only; ``out`` receives the result. Callers write paths in it as /run/..."""
    pins = package_pins(run_dir)
    args = [f"/kit{a}" if a.startswith("/run/") else a for a in fg_args]
    if out is not None:
        i = args.index("--out") + 1
        args[i] = f"/kit/out/{Path(args[i]).name}"
    mounts = [x for d in KIT_MOUNTS for x in ("-v", f"{Path(kit_root) / d}:/kit/{d}:ro")]
    mounts += tests_in_use()
    return [*_podman(connection), "run", "--rm", *(["--name", name] if name else []),
            "--memory", "4g", "--cpus", "2", "-e", "UV_CACHE_DIR=/tmp/uv", *ISOLATED, *_network_args(network),
            *(["-e", f"UV_OVERRIDE={PINS}", "-v", f"{pins}:{PINS}:ro"] if pins else []),
            *(["-v", f"{out}:/kit/out:rw"] if out else []),
            *mounts, "-v", "/dev/null:/kit/.env:ro", "-v", f"{run_dir}:/kit/run:ro", "-w", "/kit",
            scorer_image(), "python", "-m", "fg", *args]


def run_fg(fg_args: list[str], run_dir: Path, timeout_s: int = 3600, runner=subprocess.run,
           connection: str | None = None, kit_root: Path = ROOT, network: str | None = None) -> int:
    """The command's exit code; 124 if it timed out (both the build's own failure). Raises ScorerUnavailable when
    Podman itself fails (exit 125/126/127, or podman not runnable), so the step stays resumable. ``network`` is the
    run's score network; without one the container has no network (requirements cannot be installed)."""
    if "--out" not in fg_args:
        return _run(fg_args, run_dir, timeout_s, runner, connection, kit_root, network, None)
    result = Path(fg_args[fg_args.index("--out") + 1]).name
    with tempfile.TemporaryDirectory(dir=run_dir, prefix=".score-") as tmp:
        rc = _run(fg_args, run_dir, timeout_s, runner, connection, kit_root, network, Path(tmp))
        made = Path(tmp) / result
        if made.is_file() and not made.is_symlink():  # the one file asked for, and nothing else
            shutil.move(made, run_dir / result)
        return rc


def _run(fg_args, run_dir, timeout_s, runner, connection, kit_root, network, out) -> int:
    name = f"fg-score-{uuid.uuid4().hex[:12]}"
    try:
        rc = runner(podman_argv(fg_args, run_dir, kit_root, connection, name, network, out), timeout=timeout_s).returncode
    except OSError as e:
        raise ScorerUnavailable(f"podman not runnable: {e}") from e
    except subprocess.TimeoutExpired:
        try:
            rc = runner([*_podman(connection), "rm", "-f", name], capture_output=True, timeout=30).returncode
            err = "" if rc == 0 else f"rm -f exited {rc}"
        except (subprocess.TimeoutExpired, OSError) as e:
            err = f"rm -f failed: {e}"
        if err:
            print(f"warning: scorer container {name} may still be running ({err})", file=sys.stderr)
        return 124
    if rc in PODMAN_ERRORS:
        raise ScorerUnavailable(f"podman exited {rc}: {PODMAN_ERRORS[rc]} (fg {' '.join(fg_args[:1])})")
    return rc


def image_exists(connection: str | None, runner=subprocess.run) -> bool:
    return runner([*_podman(connection), "image", "exists", scorer_image()], capture_output=True).returncode == 0


def build_argv(connection: str | None) -> list[str]:
    return [*_podman(connection), "build", "-t", scorer_image(), "--build-arg", f"ANALYSERS={_analyser_pins()}",
            "-f", str(CONTAINERFILE), str(ROOT)]


def build_image(connection: str | None, runner=subprocess.run) -> int:
    return runner(build_argv(connection)).returncode
