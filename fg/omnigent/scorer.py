"""Run stage 1 scoring commands inside a throwaway Podman container (agent code never runs on the host)."""
from __future__ import annotations

import hashlib
import subprocess
import sys
import uuid
from pathlib import Path

import fg
from fg import ROOT

CONTAINERFILE = fg.KIT / "containers" / "scorer" / "Containerfile"
LOCKFILE = ROOT / "uv.lock"
PODMAN_ERRORS = {125: "podman could not run the container", 126: "the container command could not be invoked",
                 127: "the container command was not found"}


class ScorerUnavailable(Exception):
    """Podman itself failed (not the build under test); the step is left resumable."""


def _analyser_pins(tools: dict | None = None) -> str:
    from fg.quality import TOOLS
    tools = TOOLS if tools is None else tools
    return " ".join(tools[k] for k in sorted(tools))


def scorer_image(containerfile: Path = CONTAINERFILE, lockfile: Path = LOCKFILE, tools: dict | None = None) -> str:
    """Tag = version + hash of everything the image is built from, so a stale image never matches."""
    h = hashlib.sha256()
    for part in (Path(containerfile).read_bytes(), Path(lockfile).read_bytes(), _analyser_pins(tools).encode()):
        h.update(hashlib.sha256(part).digest())
    return f"localhost/fg-scorer:{fg.__version__}-{h.hexdigest()[:12]}"


SCORER_IMAGE = scorer_image()


def _podman(connection: str | None) -> list[str]:
    return ["podman", *(["--connection", connection] if connection else [])]


def podman_argv(fg_args: list[str], run_dir: Path, kit_root: Path, connection: str | None,
                name: str | None = None) -> list[str]:
    return [*_podman(connection), "run", "--rm", *(["--name", name] if name else []),
            "--memory", "4g", "--cpus", "2", "-e", "UV_CACHE_DIR=/tmp/uv",
            "-v", f"{kit_root}:/kit:ro", "-v", f"{run_dir}:/run:rw", "-w", "/kit",
            scorer_image(), "python", "-m", "fg", *fg_args]


def run_fg(fg_args: list[str], run_dir: Path, timeout_s: int = 3600, runner=subprocess.run,
           connection: str | None = None, kit_root: Path = ROOT) -> int:
    """The command's exit code; 124 if it timed out (both the build's own failure). Raises ScorerUnavailable when
    Podman itself fails (exit 125/126/127, or podman not runnable), so the step stays resumable."""
    name = f"fg-score-{uuid.uuid4().hex[:12]}"
    try:
        rc = runner(podman_argv(fg_args, run_dir, kit_root, connection, name), timeout=timeout_s).returncode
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
