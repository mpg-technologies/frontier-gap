import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import fg

from fg.eval import scorer


def test_argv_has_no_host_env_and_mounts():
    argv = scorer.podman_argv(["test", "/run/workspace"], Path("/r"), Path("/k"), None)
    assert argv[:2] == ["podman", "run"]
    assert "--connection" not in argv
    es = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
    assert es == ["UV_CACHE_DIR=/tmp/uv", "FG_AGENT_UID=1000", "FG_PRIVATE_KIT=/kit/tests-kit"]
    assert "/k/fg:/kit/fg:ro" in argv and "/k/kit:/kit/kit:ro" in argv and "/r:/kit/run:ro" in argv
    assert argv[-6:-1] == [scorer.scorer_image(), "python", "-m", "fg", "test"]
    assert argv[-1] == "/kit/run/workspace"
    with_conn = scorer.podman_argv(["x"], Path("/r"), Path("/k"), "harness")
    assert with_conn[:4] == ["podman", "--connection", "harness", "run"]


def test_scorer_installs_the_runs_pinned_packages(tmp_path):
    assert not any("UV_OVERRIDE" in a for a in scorer.podman_argv(["test"], tmp_path, Path("/k"), None))
    (tmp_path / "packages.txt").write_text("fastapi==1.0\n")
    argv = scorer.podman_argv(["test"], tmp_path, Path("/k"), None)
    assert "UV_OVERRIDE=/pins.txt" in argv and f"{tmp_path}/packages.txt:/pins.txt:ro" in argv


def test_only_the_asked_for_result_leaves_the_container(tmp_path):
    (tmp_path / "tests.json").write_text("old")
    (tmp_path / "meta.yaml").write_text("mine")

    def runner(argv, **kw):
        assert argv[-2:] == ["--out", "/kit/out/tests.json"] and argv[-3] == "/kit/run/workspace"
        out = Path(next(m for m in argv if m.endswith(":/kit/out:rw")).split(":")[0])
        (out / "tests.json").write_text("new")
        (out / "meta.yaml").write_text("forged")
        return subprocess.CompletedProcess(argv, 0)
    assert scorer.run_fg(["test", "/run/workspace", "--out", "/run/tests.json"], tmp_path, runner=runner) == 0
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == {"tests.json": "new", "meta.yaml": "mine"}


def test_a_link_in_place_of_a_result_is_refused(tmp_path):
    (tmp_path / "secret").write_text("s")

    def runner(argv, **kw):
        out = Path(next(m for m in argv if m.endswith(":/kit/out:rw")).split(":")[0])
        (out / "tests.json").symlink_to(tmp_path / "secret")
        return subprocess.CompletedProcess(argv, 0)
    scorer.run_fg(["test", "/run/workspace", "--out", "/run/tests.json"], tmp_path, runner=runner)
    assert not (tmp_path / "tests.json").exists()


def test_contract_and_pins_agree():
    import re
    pins = {ln for ln in (scorer.ROOT / "kit/task/packages.txt").read_text().splitlines() if ln and ln[0] != "#"}
    assert all(re.fullmatch(r"[a-z0-9-]+==[0-9.]+", p) for p in pins)
    named = set(re.findall(r"`([a-z]+==[0-9.]+)`", (scorer.ROOT / "kit/task/contract.md").read_text()))
    assert len(named) == 5 and named <= pins


def test_score_runs_with_only_the_scorers_kit_mounts(tmp_path):
    shutil.copytree(scorer.ROOT / "fg", tmp_path / "fg", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(scorer.ROOT / "kit" / "scoring", tmp_path / "kit" / "scoring")
    run = scorer.ROOT / "reproduction" / "scoring" / "claude-opus" / "1"
    result = subprocess.run([sys.executable, "-E", "-m", "fg", "score", str(run), "--profile", "expanded"],
                            cwd=tmp_path, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["status"] == "scored"


def test_timeout_removes_container():
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0)

    assert scorer.run_fg(["test"], Path("/r"), timeout_s=1, runner=runner) == 124
    assert calls[1][:3] == ["podman", "rm", "-f"]
    name = calls[0][calls[0].index("--name") + 1]
    assert name.startswith("fg-score-") and calls[1][-1] == name


def test_timeout_cleanup_failure_warns(capsys):
    def runner(argv, **kw):
        if argv[1:3] == ["rm", "-f"] or argv[3:5] == ["rm", "-f"]:
            raise subprocess.TimeoutExpired(argv, 1)
        raise subprocess.TimeoutExpired(argv, 1)

    assert scorer.run_fg(["test"], Path("/r"), timeout_s=1, runner=runner) == 124
    assert "fg-score-" in capsys.readouterr().err

    def missing(argv, **kw):
        if "rm" in argv:
            raise FileNotFoundError("podman")
        raise subprocess.TimeoutExpired(argv, 1)

    assert scorer.run_fg(["test"], Path("/r"), timeout_s=1, runner=missing) == 124

    def nonzero(argv, **kw):
        if "rm" in argv:
            return subprocess.CompletedProcess(argv, 1)
        raise subprocess.TimeoutExpired(argv, 1)

    assert scorer.run_fg(["test"], Path("/r"), timeout_s=1, runner=nonzero) == 124
    assert "fg-score-" in capsys.readouterr().err


def test_build_argv_pins_come_from_quality_tools():
    from fg.quality import TOOLS
    argv = scorer.build_argv(None)
    pins = " ".join(TOOLS[k] for k in sorted(TOOLS))
    assert f"ANALYSERS={pins}" in argv
    assert "-t" in argv and argv[argv.index("-t") + 1] == scorer.scorer_image()
    assert "radon==" not in Path(scorer.CONTAINERFILE).read_text()


def test_image_tag_changes_with_inputs(tmp_path):
    cf = tmp_path / "Containerfile"
    lock = tmp_path / "uv.lock"
    cf.write_text("A")
    lock.write_text("L")
    t1 = scorer.scorer_image(cf, lock)
    assert t1.startswith("localhost/fg-scorer:0.2.0-")
    assert scorer.scorer_image(cf, lock) == t1
    cf.write_text("B")
    assert scorer.scorer_image(cf, lock) != t1
    t2 = scorer.scorer_image(cf, lock)
    lock.write_text("M")
    assert scorer.scorer_image(cf, lock) != t2
    assert scorer.scorer_image(cf, lock, {"x": "x==1"}) != scorer.scorer_image(cf, lock)


@pytest.mark.parametrize("rc", [125, 126, 127])
def test_podman_own_exit_codes_are_infrastructure(rc):
    def runner(argv, **kw):
        return subprocess.CompletedProcess(argv, rc)
    with pytest.raises(scorer.ScorerUnavailable, match=str(rc)):
        scorer.run_fg(["test"], Path("/r"), runner=runner)


def test_missing_podman_is_infrastructure():
    def runner(argv, **kw):
        raise FileNotFoundError(2, "No such file or directory", "podman")
    with pytest.raises(scorer.ScorerUnavailable, match="podman"):
        scorer.run_fg(["test"], Path("/r"), runner=runner)


def test_command_failure_is_the_builds_own():
    def runner(argv, **kw):
        return subprocess.CompletedProcess(argv, 1)
    assert scorer.run_fg(["test"], Path("/r"), runner=runner) == 1


def _mounts(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]


def test_repo_root_and_env_file_are_not_reachable():
    """Agent code runs in the scorer: the repo root (with .env, the OpenRouter key) is never mounted, and /kit/.env
    is masked with an empty file whether or not the host has one."""
    argv = scorer.podman_argv(["test", "/run/workspace"], Path("/r"), Path("/k"), None)
    mounts = _mounts(argv)
    assert not any(m.split(":")[0] in ("/k", "/k/") for m in mounts)
    assert not any(m.split(":")[0].endswith(".env") for m in mounts)
    assert "/dev/null:/kit/.env:ro" in mounts
    assert {m.split(":")[0] for m in mounts} == {"/k/fg", "/k/kit", str(fg.PRIVATE), "/r", "/dev/null"}


def test_no_network_outside_a_run():
    """Without a run's score network the scorer gets no network at all (never the default podman network)."""
    argv = scorer.podman_argv(["test"], Path("/r"), Path("/k"), None)
    nets = [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]
    assert nets == ["none"]
    assert not any("PROXY" in a for a in argv)


def test_run_network_with_egress_proxy():
    argv = scorer.podman_argv(["test"], Path("/r"), Path("/k"), None, network="fg-c-1-score")
    nets = [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]
    assert nets == ["fg-c-1-score"]
    es = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "-e")
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert es[k] == "http://egress:8888"
    for k in ("NO_PROXY", "no_proxy"):  # the hidden tests talk to the app on localhost
        assert {"localhost", "127.0.0.1"} <= set(es[k].split(","))
    assert "keyproxy" not in " ".join(argv)


def test_run_fg_passes_the_network():
    seen = []

    def runner(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0)
    scorer.run_fg(["test"], Path("/r"), runner=runner, network="fg-c-1-score")
    scorer.run_fg(["test"], Path("/r"), runner=runner)
    assert seen[0][seen[0].index("--network") + 1] == "fg-c-1-score"
    assert seen[1][seen[1].index("--network") + 1] == "none"
