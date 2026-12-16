"""Container images for harness runs: names, content-hashed tags, build argv, existence checks."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import fg
from fg.eval import scorer

IMAGES: dict[str, Path] = {name: fg.KIT / "containers" / name for name in ("agent", "keyproxy", "egress")}


def image_tag(name: str) -> str:
    """Tag = version + hash of every file in the image dir (relative path and bytes), so a stale image never matches."""
    root = IMAGES[name]
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(hashlib.sha256(path.relative_to(root).as_posix().encode()).digest())
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return f"localhost/fg-{name}:{fg.__version__}-{h.hexdigest()[:12]}"


def build_argv(name: str, connection: str | None) -> list[str]:
    return [*scorer._podman(connection), "build", "-t", image_tag(name), "-f", str(IMAGES[name] / "Containerfile"),
            str(IMAGES[name])]


def image_exists(name: str, connection: str | None, runner=subprocess.run) -> bool:
    return runner([*scorer._podman(connection), "image", "exists", image_tag(name)],
                  capture_output=True).returncode == 0


def missing_images(connection: str | None, runner=subprocess.run) -> list[str]:
    missing = [n for n in IMAGES if not image_exists(n, connection, runner)]
    if not scorer.image_exists(connection, runner):
        missing.append("scorer")
    return missing
