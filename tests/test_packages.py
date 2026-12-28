import subprocess
from pathlib import Path

import pytest

from fg import packages


def _is_install(argv):
    return "uv pip install" in argv[-1]


class FakePodman:
    """Answers installs: offline ones succeed only when ``in_image``; downloads succeed unless ``broken``."""

    def __init__(self, in_image=False, broken=False, stderr="no such version"):
        self.in_image, self.broken, self.stderr, self.calls = in_image, broken, stderr, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        failed = False
        if _is_install(argv):
            offline = argv[argv.index("--network") + 1] == "none"
            failed = not self.in_image if offline else self.broken
        return subprocess.CompletedProcess(argv, int(failed), "", self.stderr if failed else "")

    @property
    def installs(self):
        return [a for a in self.calls if _is_install(a)]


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
        if _is_install(argv):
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


def test_impossible_requirements_are_the_projects_fault(app, monkeypatch):
    use(monkeypatch, broken=True, stderr="No solution found: fastapi==9.9.9 does not exist")
    with pytest.raises(packages.RequirementsUnsatisfiable, match="does not exist"):
        packages.package_args(app, "img")


def test_a_conflict_with_the_scorers_tools_is_not_the_projects_fault(app, monkeypatch):
    use(monkeypatch, broken=True, stderr=f"{packages.PROJECT_OK}\nNo solution found: anyio conflicts with httpx")
    with pytest.raises(packages.PackagesUnavailable, match="conflict with the test tools the scorer adds") as e:
        packages.package_args(app, "img")
    assert not isinstance(e.value, packages.RequirementsUnsatisfiable) and "anyio" in str(e.value)


def test_a_network_failure_while_adding_the_tools_is_not_called_a_conflict(app, monkeypatch):
    use(monkeypatch, broken=True, stderr=f"{packages.PROJECT_OK}\nFailed to fetch: https://pypi.org/simple/httpx/")
    with pytest.raises(packages.PackagesUnavailable, match="could not download"):
        packages.package_args(app, "img")


def test_without_the_tools_only_the_projects_own_packages_are_installed(app, monkeypatch):
    fake = use(monkeypatch)
    with_tools = packages.package_args(app, "img")
    assert all("pytest httpx" in a[-1] for a in fake.installs)
    before = len(fake.installs)
    alone = packages.package_args(app, "img", tools=False)
    assert not any("pytest httpx" in a[-1] for a in fake.installs[before:]) and len(fake.installs) == before + 2
    assert alone[1] != with_tools[1]  # never share a download


def test_the_install_script_says_when_the_projects_own_packages_are_in(tmp_path):
    """The real script, with a uv that fails once the test tools are added."""
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\ncase "$*" in *httpx*) echo clash >&2; exit 1;; esac\n')
    uv.chmod(0o755)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    whole, alone = (subprocess.run(["sh", "-c", s], env=env, capture_output=True, text=True)
                    for s in (packages.INSTALL + packages.INSTALL_TOOLS, packages.INSTALL))
    assert whole.returncode == 1 and whole.stderr.split() == [packages.PROJECT_OK, "clash"]
    assert alone.returncode == 0


def test_the_previous_versions_packages_are_kept_apart(tmp_path, monkeypatch):
    monkeypatch.setattr(packages, "STORE", tmp_path / "store")
    monkeypatch.setattr(packages, "_prepare", lambda files, image, conn, saved, *a: saved.mkdir(parents=True))
    (tmp_path / "requirements.txt").write_text("httpx\n")
    (tmp_path / "pins").write_text("httpx==1\n")
    now, before = (packages.package_args(tmp_path, "i", pins=tmp_path / "pins", previous=p) for p in (False, True))
    assert "UV_CACHE_DIR=/packages" in now and "UV_OVERRIDE=/pins.txt" in now
    assert before[0] == "-v" and before[1].endswith(":/packages-previous:O") and before[2:] == ["-e", "FG_PREVIOUS_CACHE=/packages-previous"]
