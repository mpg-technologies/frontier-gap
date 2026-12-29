"""The features that only a set with hard changes uses are tested on a made-up one. Which set is in use is settled when fg is
imported, so tests/hard runs in a process of its own."""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def test_the_hard_set():
    env = {**os.environ, "FG_TEST_KIT": str(HERE / "fixtures/hard-set")}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(HERE / "hard")],
                       cwd=HERE.parent, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-6000:]
