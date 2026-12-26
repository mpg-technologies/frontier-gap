"""Container images for harness runs: names, content-hashed tags, build argv, existence checks."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import fg
from fg.eval import scorer

IMAGES: dict[str, Path] = {name: fg.KIT / "containers" / name for name in ("agent", "keyproxy", "egress")}


# Test-evidence probes for scoring, built on top of the scorer image.
EVIDENCE_DIR = fg.KIT / "containers" / "evidence"


def image_tag(name: str) -> str:
    """Tag = series + hash of every file in the image dir (relative path and bytes), so a stale image never matches.
    The evidence image also counts the scorer image it is built on."""
    root = EVIDENCE_DIR if name == "evidence" else IMAGES[name]
    h = hashlib.sha256()
    if name == "evidence":
        h.update(hashlib.sha256(scorer.scorer_image().encode()).digest())
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(hashlib.sha256(path.relative_to(root).as_posix().encode()).digest())
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return f"localhost/fg-{name}:{scorer.IMAGE_SERIES}-{h.hexdigest()[:12]}"


def build_argv(name: str, connection: str | None) -> list[str]:
    if name == "evidence":
        return [*scorer._podman(connection), "build", "--build-arg", f"SCORER={scorer.scorer_image()}",
                "-t", image_tag(name), "-f", str(EVIDENCE_DIR / "Containerfile"), str(EVIDENCE_DIR)]
    return [*scorer._podman(connection), "build", "-t", image_tag(name), "-f", str(IMAGES[name] / "Containerfile"),
            str(IMAGES[name])]


def image_exists(name: str, connection: str | None, runner=subprocess.run) -> bool:
    return runner([*scorer._podman(connection), "image", "exists", image_tag(name)],
                  capture_output=True).returncode == 0


def missing_images(connection: str | None, runner=subprocess.run) -> list[str]:
    missing = [n for n in IMAGES if not image_exists(n, connection, runner)]
    if not scorer.image_exists(connection, runner):
        missing.append("scorer")
    if not image_exists("evidence", connection, runner):  # after scorer: it is built on it
        missing.append("evidence")
    return missing
