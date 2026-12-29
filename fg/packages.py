"""Python packages for offline scoring: the evidence image has common versions; anything else is downloaded once.

A download belongs to one exact requirements file and image and is never added to the shared cache. Projects without
version pins resolve against what is cached, so a shared addition would quietly change what other runs are tested with.

The download container reaches only PyPI (the egress proxy) and gets only the requirements file and the files it includes. It installs wheels
and never builds, so no package or project code runs while there is a network.
"""
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from fg import ROOT
from fg.eval.scorer import _network_args, _podman
from fg.harness import images
from fg.harness.containers import DEFAULT_NETWORK
from fg.runner import unsatisfiable

STORE = ROOT / "runs" / ".packages"
MOUNT = "/packages"
PREVIOUS = "/packages-previous"  # those of the version before the change, kept apart
PINS = "/pins.txt"
PROJECT = "/project"  # holds requirements.txt and what it includes
INCLUDE = re.compile(r"^\s*(?:-r|-c|--requirement|--constraint)[\s=]*([^\s#]+)", re.M)
IN_IMAGE = "in-image"  # marker file: the image already has everything
PROJECT_OK = "FG_PROJECT_OK"  # on stderr once the project's own requirements are in: what fails later is not its fault
# Both ways the scorer installs a project: alone (hidden tests), and then also with the test tools (fault probes).
INSTALL = f"""set -e
uv venv -q /tmp/a
uv pip install -q --python /tmp/a/bin/python -r /project/requirements.txt
echo {PROJECT_OK} >&2
"""
INSTALL_TOOLS = """uv venv -q /tmp/b
uv pip install -q --python /tmp/b/bin/python -r /project/requirements.txt pytest httpx
"""
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


class PackagesUnavailable(RuntimeError):
    """The project's packages could not be downloaded: nothing was measured."""


class RequirementsUnsatisfiable(PackagesUnavailable):
    """PyPI answered, and nothing it has meets the project's requirements: the project's own fault."""


def _requirement_files(app: Path) -> dict[str, bytes]:
    """requirements.txt first, then every file inside the project that it includes (-r, -c), by relative path."""
    root, found, todo = app.resolve(), {}, [app.resolve() / "requirements.txt"]
    while todo:
        path = todo.pop(0).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.relative_to(root).as_posix() in found:
            continue
        found[path.relative_to(root).as_posix()] = data = path.read_bytes()
        todo += [path.parent / name for name in INCLUDE.findall(data.decode(errors="replace"))]
    return found


def _install(connection, image, files, tools, *options):
    with tempfile.TemporaryDirectory(dir=STORE, prefix=".req-") as tmp:
        for name, data in files.items():
            (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / name).write_bytes(data)
        return subprocess.run([*_podman(connection), "run", "--rm", "--memory", "2g", "--cpus", "2", *options,
                               "-v", f"{Path(tmp).resolve()}:{PROJECT}:ro", image, "sh", "-c",
                               INSTALL + INSTALL_TOOLS if tools else INSTALL],
                              capture_output=True, text=True, timeout=600)


@contextmanager
def _pypi_network(connection):
    """An internal network whose only way out is the egress proxy."""
    run = f"packages-{uuid.uuid4().hex[:8]}"
    network, proxy = f"fg-{run}-score", f"fg-{run}-egress"

    def podman(*args, check=True):
        proc = subprocess.run([*_podman(connection), *args], capture_output=True, text=True, timeout=120)
        if check and proc.returncode:
            raise PackagesUnavailable(f"could not start the package proxy: {proc.stderr[-300:]}")
    try:
        podman("network", "create", "--internal", network)
        podman("run", "-d", "--name", proxy, "--network", f"{network}:alias=egress", "--network", DEFAULT_NETWORK,
               images.image_tag("egress"))
        yield network
    finally:
        podman("rm", "-f", "--ignore", proxy, check=False)
        podman("network", "rm", "-f", network, check=False)


def package_args(app: Path, image: str, connection: str | None = None, pins: Path | None = None,
                 tools: bool = True, previous: bool = False) -> list[str]:
    """Podman options that give an offline container this project's packages. ``pins``: versions that replace
    whatever the project asks for. ``tools``: also the test tools the fault probes add; the hidden tests need only the
    project's own packages. ``previous``: for the version before the change, which is installed beside the current one."""
    files = _requirement_files(Path(app))
    if not files:
        return []
    pinned = ["-v", f"{pins.resolve()}:{PINS}:ro", "-e", f"UV_OVERRIDE={PINS}"] if pins else []
    main, *included = files.items()
    key = hashlib.sha256(b"\0".join([image.encode(), main[1], *(x for n, d in included for x in (n.encode(), d)),
                                     *([pins.read_bytes()] if pins else []),
                                     *([] if tools else [b"project"])])).hexdigest()[:24]
    saved = STORE / key
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if not saved.exists():
            _prepare(files, image, connection, saved, pinned, tools)
    if previous:
        pinned = []  # the options of the current version have them already
    if (saved / IN_IMAGE).exists():
        return pinned
    # An overlay: tests may write to it, but their changes are thrown away with the container.
    mount, name = (PREVIOUS, "FG_PREVIOUS_CACHE") if previous else (MOUNT, "UV_CACHE_DIR")
    return [*pinned, "-v", f"{saved.resolve()}:{mount}:O", "-e", f"{name}={mount}"]


def _prepare(files, image, connection, saved, pinned, tools):
    STORE.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=STORE, prefix=".new-"))
    try:
        if _install(connection, image, files, tools, *pinned, "--network", "none").returncode == 0:
            (tmp / IN_IMAGE).touch()
        else:
            wanted = [ln.strip() for data in files.values() for ln in data.decode(errors="replace").splitlines()
                      if ln.strip() and not ln.startswith("#")]
            print(f"downloading packages the scorer image lacks, for: {', '.join(wanted)[:300]}", file=sys.stderr,
                  flush=True)
            with _pypi_network(connection) as network:
                proc = _install(connection, image, files, tools, *pinned, *_network_args(network), "-e", "UV_OFFLINE=0",
                                "-e", f"UV_CACHE_DIR={MOUNT}", "-v", f"{tmp.resolve()}:{MOUNT}")
            if proc.returncode:
                impossible, own_ok = unsatisfiable(proc.stderr), PROJECT_OK in proc.stderr
                if impossible and own_ok:
                    raise PackagesUnavailable("the project's packages install, but they conflict with the test tools the "
                                              f"scorer adds: {proc.stderr[-600:]}")
                kind = RequirementsUnsatisfiable if impossible else PackagesUnavailable
                raise kind(f"could not download the project's packages: {proc.stderr[-600:]}")
        tmp.replace(saved)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
