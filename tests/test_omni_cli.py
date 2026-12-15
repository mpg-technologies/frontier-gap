import json
import subprocess

import pytest

from fg import cli
from fg.omnigent import pipeline, scorer
from fg.omnigent.client import OmnigentUnavailable
from fg.omnigent.config import load_config
from fg.omnigent.doctor import ENV_KEYS, doctor
from tests.test_omni_client import CID, SECRET, make

ENV = "FG_OMNIGENT_URL=http://omni.test\nFG_OMNIGENT_CLIENT_ID=id\nFG_OMNIGENT_CLIENT_SECRET=sec\n"


class Podman:
    def __init__(self, rc=0):
        self.rc, self.calls = rc, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.rc)


SERVED = {"deepseek/deepseek-v4.1-flash-1017": ["deepinfra/fp8", "fireworks"],
          "anthropic/claude-opus-5.5": ["anthropic", "amazon-bedrock"],
          "anthropic/claude-sonnet-5.5": ["anthropic", "google-vertex/global"],
          "openai/gpt-6.2-sol": ["openai", "azure"]}


@pytest.fixture(autouse=True)
def openrouter(monkeypatch):
    """Doctor's provider check reads OpenRouter's public endpoint list; tests never touch the network."""
    served = dict(SERVED)
    monkeypatch.setattr("fg.omnigent.doctor.openrouter_endpoints", lambda model: served.get(model, []))
    return served


def run_doctor(tmp_path, env=ENV, **kw):
    fake, client, clock = make()
    env_file = tmp_path / ".env"
    if env is not None:
        env_file.write_text(env)
    kw.setdefault("runner", Podman())
    checks = doctor(lambda: client, load_config(), env_file=env_file, agents_cache=tmp_path / "agents.json",
                    now=clock, sleep=clock.sleep, **kw)
    return fake, checks


def test_doctor_reports_each_check(tmp_path):
    fake, checks = run_doctor(tmp_path)
    by = {c.name: c for c in checks}
    assert [c.name for c in checks][:4] == [".env", "token", "health", "agent install"]
    failed = [c.name for c in checks if not c.ok]
    assert failed == ["harness:opencode-deepseek"]
    assert by["harness:opencode-deepseek"].fix == "add OpenCode to the agent-poc sandbox image"
    assert by["harness:claude-opus"].ok and by["harness:pi-deepseek"].ok
    assert by["podman"].ok and by["scorer image"].ok
    assert fake.agents == {}  # probe agent deleted again


def test_doctor_image_missing_offers_build_command(tmp_path):
    class NoImage(Podman):
        def __call__(self, argv, **kw):
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 1 if "exists" in argv else 0)
    _, checks = run_doctor(tmp_path, runner=NoImage())
    img = next(c for c in checks if c.name == "scorer image")
    assert not img.ok and img.fix.startswith("podman build")


def test_doctor_missing_env(tmp_path):
    _, checks = run_doctor(tmp_path, env="FG_OMNIGENT_URL=http://x\n")
    assert len(checks) == 1 and checks[0].name == ".env" and not checks[0].ok
    assert ".env" in checks[0].fix
    _, checks = run_doctor(tmp_path, env=None)
    assert len(checks) == 1 and not checks[0].ok


def test_doctor_bad_secret_fails_token(tmp_path):
    fake, client, clock = make(secret="wrong")
    (tmp_path / ".env").write_text(ENV)
    checks = doctor(lambda: client, load_config(), env_file=tmp_path / ".env", runner=Podman(),
                    now=clock, sleep=clock.sleep)
    assert not next(c for c in checks if c.name == "token").ok
    assert SECRET not in json.dumps([c.__dict__ for c in checks])


def test_doctor_deep_one_message_per_combo_and_role(tmp_path):
    fake, client, clock = make()
    for name in ("fg-build-claude-opus", "fg-build-pi-deepseek", "fg-simuser", "fg-reviewer"):
        fake.script(name, [lambda s, t: s.say("ok")])
    (tmp_path / ".env").write_text(ENV)
    checks = doctor(lambda: client, load_config(), deep=True, env_file=tmp_path / ".env", runner=Podman(),
                    agents_cache=tmp_path / "agents.json", now=clock, sleep=clock.sleep)
    deep = {c.name: c for c in checks if c.name.startswith("deep:")}
    assert len(deep) == 5  # 3 combos + simuser + reviewer; maintainers share their combo's harness and model
    assert deep["deep:fg-build-claude-opus"].ok and deep["deep:fg-reviewer"].ok
    assert not deep["deep:fg-build-opencode-deepseek"].ok
    assert fake.sessions == {}


def test_doctor_deep_runner_never_binds_still_deletes_session(tmp_path):
    fake, client, clock = make()
    fake.bind_after = 10**6
    (tmp_path / ".env").write_text(ENV)
    checks = doctor(lambda: client, load_config(), deep=True, env_file=tmp_path / ".env", runner=Podman(),
                    agents_cache=tmp_path / "agents.json", now=clock, sleep=clock.sleep)
    deep = [c for c in checks if c.name.startswith("deep:") and "skipped" not in c.detail]
    assert deep and not any(c.ok for c in deep) and all("runner" in c.detail for c in deep)
    assert fake.sessions == {}  # every probe session was held and deleted


def test_cleanup_requires_confirmation(tmp_path):
    fake, client, clock = make()
    aid = client.install_agent("name: fg-simuser\nharness: claude-sdk\n")
    client.create_session(aid, "fg:x:1:build")
    keep = client.create_session(aid, "my own session")
    (tmp_path / ".env").write_text(ENV)

    def go(answer):
        return doctor(lambda: client, load_config(), cleanup=True, confirm=lambda prompt: answer,
                      env_file=tmp_path / ".env", runner=Podman(), now=clock, sleep=clock.sleep)[-1]
    assert "left in place" in go("n").detail and len(fake.sessions) == 2
    assert "deleted 1" in go("y").detail
    assert list(fake.sessions) == [keep]


# -- CLI ---------------------------------------------------------------------------------------------------


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "_make_client", lambda: object())
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: True)  # never runs podman
    calls = []

    def fake_pipeline(ctx, from_step=None):
        calls.append((ctx.combo, ctx.n, from_step))
        ctx.state["done"] = True
        ctx.save()
        return ctx.state
    monkeypatch.setattr(pipeline, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(pipeline, "run_step", lambda ctx, step: calls.append((ctx.combo, ctx.n, step)))
    return tmp_path / "runs", calls


def seed(root, combo, n, done=False, steps=()):
    d = root / combo / str(n)
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps(
        {"combo": combo, "run": n, "steps": {s: {"status": "done"} for s in steps}, "not_scored": False,
         "done": done}))
    return d


def test_run_refuses_unavailable_combo(runs, capsys):
    root, calls = runs
    assert cli.main(["run", "--combo", "opencode-deepseek"]) == 2
    assert "OpenCode" in capsys.readouterr().err
    assert cli.main(["run", "--combo", "nope"]) == 2
    assert calls == []


def test_run_resumes_unfinished_first(runs):
    root, calls = runs
    seed(root, "claude-opus", 1)
    seed(root, "claude-opus", 2, done=True)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "2"]) == 0
    assert [(c, n) for c, n, _ in calls] == [("claude-opus", 1), ("claude-opus", 3), ("claude-opus", 4)]


def test_run_unavailable_server_exits_1_resumable(runs, monkeypatch, capsys):
    def boom(ctx, from_step=None):
        raise OmnigentUnavailable("gone")
    monkeypatch.setattr(pipeline, "run_pipeline", boom)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 1
    assert "resumable" in capsys.readouterr().err


def test_run_scorer_unavailable_exits_1_resumable(runs, monkeypatch, capsys):
    def boom(ctx, from_step=None):
        raise scorer.ScorerUnavailable("podman exited 125")
    monkeypatch.setattr(pipeline, "run_pipeline", boom)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 1
    err = capsys.readouterr().err
    assert "125" in err and "resumable" in err


def test_run_refuses_without_scorer_image(runs, monkeypatch, capsys):
    root, calls = runs
    seed(root, "claude-opus", 1)
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: False)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 2
    err = capsys.readouterr().err
    assert scorer.scorer_image() in err and "podman build" in err
    assert calls == []  # neither the unfinished run nor a new one was started


def test_run_step_refuses_completed_step_without_force(runs, capsys):
    root, calls = runs
    d = seed(root, "claude-opus", 1, steps=("build", "fetch"))
    assert cli.main(["run-step", str(d), "fetch"]) == 2
    assert cli.main(["run-step", str(d), "build"]) == 2  # a later step is done
    assert "--force" in capsys.readouterr().err
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "0", "--from-step", "fetch"]) == 2
    assert calls == []
    assert cli.main(["run-step", str(d), "score-build"]) == 0
    assert calls == [("claude-opus", 1, "score-build")]


def test_run_step_force_allowed(runs):
    root, calls = runs
    d = seed(root, "claude-opus", 1, steps=("build", "fetch"))
    assert cli.main(["run-step", str(d), "fetch", "--force"]) == 0
    assert calls == [("claude-opus", 1, "fetch")]


def test_run_step_unknown_step(runs):
    root, _ = runs
    d = seed(root, "claude-opus", 1)
    assert cli.main(["run-step", str(d), "bogus"]) == 2


def test_agents_sync_idempotent(tmp_path, monkeypatch, capsys):
    fake, client, _ = make()
    monkeypatch.setattr(cli, "_make_client", lambda: client)
    monkeypatch.setattr(pipeline, "RUNS", tmp_path / "runs")
    assert cli.main(["agents", "sync"]) == 0
    n = len(fake.agents)
    versions = {a["name"]: a["version"] for a in fake.agents.values()}
    assert cli.main(["agents", "sync"]) == 0
    assert {a["name"]: a["version"] for a in fake.agents.values()} == versions and len(fake.agents) == n == 8  # 3 builders, 3 maintainers, simuser, reviewer


def test_doctor_cli_exit_code(tmp_path, monkeypatch, capsys):
    fake, client, clock = make()
    monkeypatch.setattr(cli, "_make_client", lambda: client)
    monkeypatch.setattr("fg.omnigent.doctor.ROOT", tmp_path)
    (tmp_path / ".env").write_text(ENV)
    monkeypatch.setattr(subprocess, "run", Podman())
    assert cli.main(["doctor"]) == 1  # opencode unavailable
    out = capsys.readouterr().out
    assert "[FAIL] harness:opencode-deepseek" in out and "fix: add OpenCode" in out


class Flaky:
    """Proxy over the client that raises chosen errors from chosen methods."""

    def __init__(self, client, **raises):
        self._c, self._raises = client, raises

    def __getattr__(self, name):
        if name in self._raises:
            def boom(*a, **kw):
                raise self._raises[name]
            return boom
        return getattr(self._c, name)


def test_doctor_url_is_optional(tmp_path):
    env = "FG_OMNIGENT_CLIENT_ID=id\nFG_OMNIGENT_CLIENT_SECRET=sec\n"
    _, checks = run_doctor(tmp_path, env=env)
    assert checks[0].ok and "optional" in checks[0].detail and len(checks) > 1


def test_doctor_deep_error_is_a_failed_check_and_continues(tmp_path):
    fake, client, clock = make()
    flaky = Flaky(client, send_message=ValueError("bad payload"))
    (tmp_path / ".env").write_text(ENV)
    aid = client.install_agent("name: fg-simuser\nharness: claude-sdk\n")
    client.create_session(aid, "fg:x:1:build")
    checks = doctor(lambda: flaky, load_config(), deep=True, cleanup=True, confirm=lambda p: "y",
                    env_file=tmp_path / ".env", runner=Podman(), agents_cache=tmp_path / "agents.json",
                    now=clock, sleep=clock.sleep)
    deep = [c for c in checks if c.name.startswith("deep:") and "bad payload" in c.detail]
    assert deep and not any(c.ok for c in deep)
    assert checks[-1].name == "cleanup" and checks[-1].ok
    assert fake.sessions == {}  # deep sessions deleted, stale one cleaned


def test_doctor_server_down_reports_and_continues(tmp_path):
    fake, client, clock = make()
    flaky = Flaky(client, health=OmnigentUnavailable("down"), _auth=OmnigentUnavailable("down"))
    (tmp_path / ".env").write_text(ENV)
    checks = doctor(lambda: flaky, load_config(), deep=True, cleanup=True, env_file=tmp_path / ".env",
                    runner=Podman(), now=clock, sleep=clock.sleep)
    by = {c.name: c for c in checks}
    assert not by["token"].ok and not by["health"].ok
    assert by["podman"].ok and by["scorer image"].ok and "cleanup" in by


def test_doctor_checks_each_provider_pin(tmp_path):
    _, checks = run_doctor(tmp_path)
    pins = {c.name: c for c in checks if c.name.startswith("provider:")}
    assert set(pins) == {"provider:deepseek/deepseek-v4.1-flash-1017@deepinfra/fp8",
                         "provider:anthropic/claude-opus-5.5@anthropic", "provider:openai/gpt-6.2-sol@openai"}
    assert all(c.ok for c in pins.values())


def test_doctor_fails_a_pin_the_provider_does_not_serve(tmp_path, openrouter):
    openrouter["deepseek/deepseek-v4.1-flash-1017"] = ["deepinfra/fp4"]
    _, checks = run_doctor(tmp_path)
    c = next(c for c in checks if c.name == "provider:deepseek/deepseek-v4.1-flash-1017@deepinfra/fp8")
    assert not c.ok and "deepinfra/fp4" in c.detail and c.fix


def test_doctor_openrouter_unreachable_fails_pin_checks(tmp_path, monkeypatch):
    def down(model):
        raise OSError("network unreachable")
    monkeypatch.setattr("fg.omnigent.doctor.openrouter_endpoints", down)
    _, checks = run_doctor(tmp_path)
    pins = [c for c in checks if c.name.startswith("provider:")]
    assert pins and not any(c.ok for c in pins) and "unreachable" in pins[0].detail
    assert checks[-1].name == "scorer image"  # later checks still ran
