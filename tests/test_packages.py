import subprocess
from pathlib import Path

import pytest

from fg import packages


class FakePodman:
    """Answers installs: offline ones succeed only when ``in_image``; downloads succeed unless ``broken``."""

    def __init__(self, in_image=False, broken=False):
        self.in_image, self.broken, self.calls = in_image, broken, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        failed = False
        if packages.INSTALL in argv:
            offline = argv[argv.index("--network") + 1] == "none"
            failed = not self.in_image if offline else self.broken
        return subprocess.CompletedProcess(argv, int(failed), "", "no such version" if failed else "")

    @property
    def installs(self):
        return [a for a in self.calls if packages.INSTALL in a]


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(packages, "STORE", tmp_path / "store")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/requirements.txt").write_text("fastapi==9.9.9\n")
    return tmp_path / "app"


def use(monkeypatch, **kw):
    fake = FakePodman(**kw)
    monkeypatch.setattr(packages.subprocess, "run", fake)
    return fake


def test_image_packages_need_no_download(app, monkeypatch):
    fake = use(monkeypatch, in_image=True)
    assert packages.package_args(app, "img") == packages.package_args(app, "img") == []
    assert len(fake.calls) == 1  # checked once, offline, no proxy started


def test_missing_packages_are_downloaded_once_from_pypi_only(app, monkeypatch):
    fake = use(monkeypatch)
    args = packages.package_args(app, "img")
    assert args[1].endswith(":/packages:O") and args[3] == "UV_CACHE_DIR=/packages"
    download = fake.installs[1]
    network = download[download.index("--network") + 1]
    assert ["--internal", network] == next(a for a in fake.calls if "create" in a)[-2:]
    assert "HTTPS_PROXY=http://egress:8888" in download and "UV_OFFLINE=0" in download
    mounts = [download[i + 1] for i, x in enumerate(download) if x == "-v"]
    assert len(mounts) == 2 and any(m.endswith(":/project:ro") for m in mounts)
    assert "network" in fake.calls[-1] and "rm" in fake.calls[-1]  # proxy and network removed
    count = len(fake.calls)
    assert packages.package_args(app, "img") == args and len(fake.calls) == count
    (app / "requirements.txt").write_text("fastapi==9.9.8\n")  # other requirements never share a download
    assert packages.package_args(app, "img")[1] != args[1]


def test_included_requirements_files_come_along(app, monkeypatch):
    fake = use(monkeypatch)
    (app / "reqs").mkdir()
    (app / "requirements.txt").write_text("-r reqs/base.txt\n--constraint=limits.txt\npytest\n")
    (app / "reqs/base.txt").write_text("-r more.txt\n-r base.txt\n-r ../../secret.txt\nfastapi\n")
    (app / "reqs/more.txt").write_text("idna\n")
    (app / "limits.txt").write_text("idna<4\n")
    (app / "main.py").write_text("")
    (app.parent / "secret.txt").write_text("outside the project")
    seen = []

    def spy(argv, **kw):
        if packages.INSTALL in argv:
            folder = next(m for m in argv if m.endswith(f":{packages.PROJECT}:ro")).split(":")[0]
            seen.append({p.relative_to(folder).as_posix() for p in Path(folder).rglob("*") if p.is_file()})
        return fake(argv, **kw)
    monkeypatch.setattr(packages.subprocess, "run", spy)
    first = packages.package_args(app, "img")
    assert seen == [{"requirements.txt", "reqs/base.txt", "reqs/more.txt", "limits.txt"}] * 2
    (app / "reqs/more.txt").write_text("idna==3.22\n")
    assert packages.package_args(app, "img")[1] != first[1]  # a changed include is another set of packages


def test_pins_replace_the_projects_versions(app, tmp_path, monkeypatch):
    fake = use(monkeypatch, in_image=True)
    pins = tmp_path / "packages.txt"
    pins.write_text("fastapi==1.0\n")
    assert packages.package_args(app, "img") == []
    args = packages.package_args(app, "img", pins=pins)
    assert args == ["-v", f"{pins}:/pins.txt:ro", "-e", "UV_OVERRIDE=/pins.txt"]
    assert "UV_OVERRIDE=/pins.txt" in fake.installs[-1] and len(fake.installs) == 2  # checked again with the pins


def test_failed_download_is_an_error_and_is_retried(app, monkeypatch):
    fake = use(monkeypatch, broken=True)
    with pytest.raises(packages.PackagesUnavailable, match="no such version"):
        packages.package_args(app, "img")
    assert "network" in fake.calls[-1] and "rm" in fake.calls[-1] and list(packages.STORE.iterdir()) == []
    fake.broken = False
    assert packages.package_args(app, "img")
