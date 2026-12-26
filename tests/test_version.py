"""One version number everywhere, and a release never disturbs images or saved measurements."""
import re
import tomllib

import pytest

import fg
from fg import ROOT, cli
from fg.eval import scorer
from fg.harness import images


def test_every_place_names_the_same_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    lock = next(p for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"] if p["name"] == "frontier-gap")
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", (ROOT / "CHANGELOG.md").read_text(), re.M)
    assert project == lock["version"] == released[0] == fg.__version__


def test_the_command_prints_its_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and capsys.readouterr().out.strip() == f"fg {fg.__version__}"


def test_a_release_keeps_the_images(tmp_path, monkeypatch):
    """New image names would mean rebuilding, and a rebuilt evidence image means remeasuring every saved run."""
    before = [scorer.scorer_image(), *(images.image_tag(n) for n in ("agent", "keyproxy", "egress", "evidence"))]
    lock = tmp_path / "uv.lock"
    text = scorer.LOCKFILE.read_text()
    lock.write_text(text.replace(f'name = "frontier-gap"\nversion = "{fg.__version__}"',
                                 'name = "frontier-gap"\nversion = "99.0.0"'))
    assert lock.read_text() != text
    assert scorer.scorer_image(lockfile=lock) == before[0]
    monkeypatch.setattr(fg, "__version__", "99.0.0")
    assert [scorer.scorer_image(), *(images.image_tag(n) for n in ("agent", "keyproxy", "egress", "evidence"))] == before
    lock.write_text(text.replace('name = "httpx"\nversion = "', 'name = "httpx"\nversion = "9'))
    assert lock.read_text() != text and scorer.scorer_image(lockfile=lock) != before[0]
