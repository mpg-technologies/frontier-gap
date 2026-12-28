"""Inside the scorer container, submitted code runs as its own user, so it cannot reach the kit or the run's records.

The kit, the run folder and the results are all under /kit, which only root may enter. The scorer stays root; every
process that runs submitted code is started with ``as_agent()``. Outside the container none of this does anything.
"""
import os
import tempfile
from pathlib import Path

HOME = "/tmp/agent-home"
SEALED = "/kit"
UID = "FG_AGENT_UID"  # set by fg.eval.scorer


def active() -> bool:
    return bool(os.environ.get(UID)) and os.geteuid() == 0


def as_agent() -> dict:
    """subprocess options for a process that runs submitted code."""
    if not active():
        return {}
    uid = int(os.environ[UID])
    return {"user": uid, "group": uid, "extra_groups": []}


def cwd() -> str | None:
    """Where to start a process that needs no particular folder: the agent user cannot enter the scorer's own."""
    return HOME if active() else None


def give(path: Path) -> None:
    """Hand a file or folder tree to the agent user. Links are changed themselves, never what they point to."""
    if not active():
        return
    uid = int(os.environ[UID])
    os.chown(path, uid, uid, follow_symlinks=False)
    if Path(path).is_dir() and not Path(path).is_symlink():
        for folder, dirs, files in os.walk(path):
            for name in (*dirs, *files):
                os.chown(os.path.join(folder, name), uid, uid, follow_symlinks=False)


def scratch(prefix: str) -> Path:
    """A new temporary folder that submitted code may write to."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    give(path)
    return path


def start() -> None:
    """Close off the scorer's files. Called once, before any submitted code runs."""
    if not active():
        return
    os.chmod(SEALED, 0o700)
    Path(HOME).mkdir(exist_ok=True)
    give(Path(HOME))
    for name in ("UV_CACHE_DIR", "FG_PREVIOUS_CACHE"):
        cache = os.environ.get(name)
        if cache and Path(cache).is_dir():
            give(Path(cache))
