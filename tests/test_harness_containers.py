import subprocess
from pathlib import Path

import pytest

from fg.harness import images
from fg.harness.containers import AGENT_ENV_BUILD, Podman, PodmanUnavailable
from fg.harness.types import ContainerSpec

KEY = "sk-or-v1-TESTKEY"


class Recorder:
    """Stands in for subprocess.run: records (argv, env) and answers `exists` per a set of existing names."""

    def __init__(self, existing=(), returncode=0, stdout="", images=None):
        self.calls: list[tuple[list[str], dict | None]] = []
        self.existing, self.returncode, self.stdout = set(existing), returncode, stdout
        self.images = images or {}  # container name -> the image `inspect` reports

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw.get("env")))
        if "exists" in argv:
            return subprocess.CompletedProcess(argv, 0 if argv[-1] in self.existing else 1, "", "")
        if "inspect" in argv:
            return subprocess.CompletedProcess(argv, 0, self.images.get(argv[-1], "") + "\n", "")
        out = self.stdout.get("network" if "network" in argv else "ps", "") if isinstance(self.stdout, dict) \
            else self.stdout
        return subprocess.CompletedProcess(argv, self.returncode, out, "boom")

    def argvs(self, *words):
        return [a for a, _ in self.calls if all(w in a for w in words)]


@pytest.fixture
def env_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text(f"OPENROUTER_API_KEY={KEY}\n")
    return f


def podman(env_file, rec, connection=None):
    return Podman(connection, env_file, runner=rec)


def test_key_never_in_argv(env_file):
    rec = Recorder()
    podman(env_file, rec).ensure_run("c-1")
    assert not any(KEY in " ".join(a) for a, _ in rec.calls)
    with_env = [(a, e) for a, e in rec.calls if e and KEY in e.values()]
    assert len(with_env) == 1
    argv, env = with_env[0]
    assert "run" in argv and "fg-c-1-keyproxy" in argv and "OPENROUTER_API_KEY" in argv
    assert env["OPENROUTER_API_KEY"] == KEY


def test_networks_internal_and_proxies_attached(env_file, tmp_path):
    rec = Recorder()
    p = podman(env_file, rec)
    p.ensure_run("c-1")
    creates = rec.argvs("network", "create")
    assert {a[-1] for a in creates} == {"fg-c-1-build", "fg-c-1-judge", "fg-c-1-score"}
    assert all("--internal" in a for a in creates)
    kp = rec.argvs("run", "fg-c-1-keyproxy")[0]
    assert {"fg-c-1-build:alias=keyproxy", "fg-c-1-judge:alias=keyproxy", "podman"} <= set(kp)
    assert kp[-1] == images.image_tag("keyproxy")
    eg = rec.argvs("run", "fg-c-1-egress")[0]
    assert {"fg-c-1-build:alias=egress", "fg-c-1-score:alias=egress", "podman"} <= set(eg)
    assert not any("judge" in x for x in eg)
    assert not any("score" in x for x in kp)  # the scorer runs agent code: it must not reach the key proxy
    p.start(ContainerSpec("fg-c-1-agent", "img", {tmp_path: "/work"}, dict(AGENT_ENV_BUILD), ["fg-c-1-build"]))
    agent = rec.argvs("run", "fg-c-1-agent")[0]
    nets = [agent[i + 1] for i, x in enumerate(agent) if x == "--network"]
    assert nets == ["fg-c-1-build"]
    assert "http://egress:8888" in AGENT_ENV_BUILD.values() and AGENT_ENV_BUILD["NO_PROXY"] == "keyproxy"


CURRENT = {"fg-c-1-keyproxy": f"{images.image_tag('keyproxy')}|fg-c-1-build fg-c-1-judge podman ",
           "fg-c-1-egress": f"{images.image_tag('egress')}|fg-c-1-build fg-c-1-score podman "}
EXISTING = {"fg-c-1-build", "fg-c-1-judge", "fg-c-1-score", "fg-c-1-keyproxy", "fg-c-1-egress"}


def test_ensure_run_is_idempotent(env_file):
    rec = Recorder(existing=EXISTING, images=CURRENT)
    podman(env_file, rec).ensure_run("c-1")
    assert not rec.argvs("network", "create") and not rec.argvs("run")
    assert rec.argvs("start", "fg-c-1-keyproxy") and rec.argvs("start", "fg-c-1-egress")


def test_ensure_run_recreates_proxy_on_a_stale_image(env_file):
    """A proxy container left from an older image (e.g. the egress before its resolver fix) is replaced."""
    stale = {**CURRENT, "fg-c-1-egress": "localhost/fg-egress:0.1.0-000000000000|fg-c-1-build fg-c-1-score podman "}
    rec = Recorder(existing=EXISTING, images=stale)
    podman(env_file, rec).ensure_run("c-1")
    assert rec.argvs("start", "fg-c-1-keyproxy") and not rec.argvs("run", "fg-c-1-keyproxy")
    names = [a for a, _ in rec.calls if "fg-c-1-egress" in a]
    assert any("rm" in a and "-f" in a for a in names)
    run = rec.argvs("run", "fg-c-1-egress")
    assert len(run) == 1 and run[0][-1] == images.image_tag("egress")
    assert [a for a in names if "rm" in a] and names.index(next(a for a in names if "rm" in a)) < names.index(run[0])
    assert not rec.argvs("start", "fg-c-1-egress")


def test_ensure_run_recreates_egress_missing_the_score_network(env_file):
    """An egress from a run started before the score network existed is replaced, so a resumed run's scorer
    reaches PyPI."""
    old = {**CURRENT, "fg-c-1-egress": f"{images.image_tag('egress')}|fg-c-1-build podman "}
    rec = Recorder(existing=EXISTING, images=old)
    podman(env_file, rec).ensure_run("c-1")
    run = rec.argvs("run", "fg-c-1-egress")
    assert len(run) == 1 and "fg-c-1-score:alias=egress" in run[0]
    assert not rec.argvs("start", "fg-c-1-egress") and rec.argvs("start", "fg-c-1-keyproxy")


def test_ensure_run_needs_key(tmp_path):
    f = tmp_path / ".env"
    f.write_text("OTHER=1\n")
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        podman(f, Recorder()).ensure_run("c-1")


def test_start_replaces_existing_container(env_file, tmp_path):
    rec = Recorder()
    spec = ContainerSpec("fg-c-1-s", "img", {tmp_path / "h": "/home/agent", Path("/w"): "/work"}, {"A": "b"},
                         ["n"], aliases=["x", "y"])
    podman(env_file, rec).start(spec)
    argvs = [a for a, _ in rec.calls]
    rm = next(i for i, a in enumerate(argvs) if "rm" in a)
    run = next(i for i, a in enumerate(argvs) if "run" in a)
    assert rm < run and argvs[rm][-3:] == ["-f", "--ignore", "fg-c-1-s"]
    r = argvs[run]
    assert "n:alias=x,alias=y" in r and "keep-id:uid=1000,gid=1000" in r
    assert f"{tmp_path / 'h'}:/home/agent" in r and "/w:/work" in r and "A=b" in r and r[-1] == "img"


@pytest.mark.parametrize("code", [125, 126, 127])
def test_podman_125_raises_unavailable(env_file, code):
    with pytest.raises(PodmanUnavailable):
        podman(env_file, Recorder(returncode=code)).list_fg()


def test_podman_missing_raises_unavailable(env_file):
    def boom(*a, **k):
        raise FileNotFoundError("podman")
    with pytest.raises(PodmanUnavailable):
        Podman(None, env_file, runner=boom).list_fg()
    with pytest.raises(PodmanUnavailable):
        Podman(None, env_file, popen=boom).exec("x", ["true"])


def test_other_failure_raises_called_process_error(env_file):
    with pytest.raises(subprocess.CalledProcessError):
        podman(env_file, Recorder(returncode=1)).list_fg()


def test_connection_flag(env_file, tmp_path):
    rec = Recorder()
    p = podman(env_file, rec, connection="m")
    p.ensure_run("c-1")
    p.start(ContainerSpec("fg-c-1-s", "img", {}, {}, ["n"]))
    p.remove("x")
    p.list_fg()
    assert rec.calls and all(a[:3] == ["podman", "--connection", "m"] for a, _ in rec.calls)


def test_exec_popen_args(env_file):
    seen = {}

    def popen(argv, **kw):
        seen.update(argv=argv, **kw)
        return "proc"

    assert Podman("m", env_file, popen=popen).exec("fg-c-1-s", ["echo", "hi"]) == "proc"
    assert seen["argv"] == ["podman", "--connection", "m", "exec", "fg-c-1-s", "echo", "hi"]
    assert seen["stdin"] == subprocess.DEVNULL and seen["stdout"] == subprocess.PIPE
    assert seen["stderr"] == subprocess.PIPE and seen["text"] is True


def test_remove_ignores_missing(env_file):
    rec = Recorder(returncode=1)
    podman(env_file, rec).remove("gone")  # no raise


def test_list_fg_and_teardown(env_file):
    rec = Recorder(stdout={"ps": "fg-c-1-s\nfg-c-10-s\nother\n",
                           "network": "fg-c-1-build\nfg-c-1-judge\nfg-c-1-score\npodman\n"})
    p = podman(env_file, rec)
    assert "other" not in p.list_fg()
    rec.calls.clear()
    p.teardown_run("c-1")
    removed = [a[-1] for a in rec.argvs("rm") if "network" not in a]
    assert removed == ["fg-c-1-s"]  # not fg-c-10-s, not networks
    assert {a[-1] for a in rec.argvs("network", "rm")} == {"fg-c-1-build", "fg-c-1-judge", "fg-c-1-score"}
