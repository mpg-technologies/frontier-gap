import json
import subprocess
import sys

import pytest
import yaml

import fg
from fg import cli
from fg.eval import pipeline, scorer
from fg.eval.config import load_config
from fg.eval import doctor as doctor_module
from fg.eval.doctor import doctor, format_checks
from fg.eval.pipeline import run_pipeline
from fg.harness import images
from fg.harness.containers import PodmanUnavailable
from fg.run_artifacts import TASK_VERSION
from tests.fake_containers import FakeContainers, claude_lines, codex_lines, pi_lines

KEY = "sk-or-secret-key-123"
ENV = f"OPENROUTER_API_KEY={KEY}\n"


class Podman:
    """Recording stand-in for subprocess.run: every podman command exits 0 unless an argv matches ``fail``."""

    def __init__(self, fail=()):
        self.fail, self.calls = tuple(fail), []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 1 if any(f in argv for f in self.fail) else 0)


class KeyContainers:
    """Containers double for the key check: the throwaway container's curl prints ``code``."""

    def __init__(self, code="200", ensure_error=None):
        self.code, self.ensure_error = code, ensure_error
        self.events, self.names = [], []

    def ensure_run(self, run_id):
        self.events.append(("ensure_run", run_id))
        if self.ensure_error:
            raise self.ensure_error

    def start(self, spec):
        self.events.append(("start", spec.name))
        self.spec = spec

    def exec(self, name, argv):
        self.events.append(("exec", argv))
        return subprocess.Popen([sys.executable, "-c", f"print({self.code!r}, end='')"], stdout=subprocess.PIPE,
                                text=True)

    def remove(self, name):
        self.events.append(("remove", name))

    def teardown_run(self, run_id):
        self.events.append(("teardown_run", run_id))

    def list_fg(self):
        return list(self.names)


SERVED = {"deepseek/deepseek-v4.1-flash-1017": {"deepinfra/fp8": 393216, "fireworks": 943718},
          "deepseek/deepseek-v4.1-flash-1214": {"deepinfra/fp8": 393216},
          "thinkingmachines/inkling-2-small": {"deepinfra/fp4": 943718},
          "qwen/qwen4-35b-a3b": {"deepinfra/fp4": 943718, "morph/fp8": 131072},
          "anthropic/claude-opus-5.5": {"anthropic": 128000, "amazon-bedrock": 128000},
          "anthropic/claude-sonnet-5.5": {"anthropic": 128000, "google-vertex/global": 128000},
          "meta/muse-glimmer-1.5": {"deepinfra/fp4": 943718, "inworld": 943718},
          "mistralai/mistral-5-flash": {"mistral/zdr": 262144},
          "openai/gpt-6.2-sol": {"openai": 128000, "azure": 128000}}


@pytest.fixture(autouse=True)
def openrouter(monkeypatch):
    """Doctor's provider check reads OpenRouter's public endpoint list; tests never touch the network."""
    served = dict(SERVED)
    monkeypatch.setattr("fg.eval.doctor.openrouter_endpoints", lambda model: served.get(model, {}))
    monkeypatch.setattr("fg.eval.doctor.openrouter_efforts", lambda: {
        r.model: ["low", *(o.reasoning_effort for o in load_config().all_roles() if o.model == r.model and o.reasoning_effort)]
        for r in load_config().all_roles() if r.reasoning_effort})
    monkeypatch.setattr("fg.eval.doctor.openrouter_balance", lambda key: 20.0)
    monkeypatch.setattr("fg.eval.doctor._route_problem", lambda role, home, key: None)
    return served


ROUTE_PROBLEM = doctor_module._route_problem


def session_file(home, role, **fields):
    folder = home / doctor_module.SESSION_FILES[role.harness][0]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "s.jsonl").write_text(json.dumps(fields) + "\n")


def test_doctor_checks_the_provider_and_level_a_round_really_used(tmp_path, monkeypatch):
    role = load_config().combos["pi-deepseek-1214-high"]
    monkeypatch.setattr("fg.eval.doctor.time.sleep", lambda s: None)
    served = {"round": ["DeepInfra"]}
    wrong = []
    monkeypatch.setattr("fg.eval.doctor.served_by", lambda sessions, key: (served, wrong))
    session_file(tmp_path, role, thinkingLevel="high")
    assert ROUTE_PROBLEM(role, tmp_path, KEY) is None
    session_file(tmp_path, role, thinkingLevel="medium")
    assert "medium, not high" in ROUTE_PROBLEM(role, tmp_path, KEY)
    session_file(tmp_path, role, other=1)
    assert "does not record" in ROUTE_PROBLEM(role, tmp_path, KEY)
    wrong.append("round")
    assert "not deepinfra" in ROUTE_PROBLEM(role, tmp_path, KEY)
    wrong.clear()
    served["round"] = "unconfirmed"
    assert "no record" in ROUTE_PROBLEM(role, tmp_path, KEY)


def test_doctor_deep_fails_a_round_on_the_wrong_route(tmp_path, monkeypatch):
    monkeypatch.setattr("fg.eval.doctor._route_problem", lambda role, home, key: "ran at reasoning level low")
    _, checks = run_doctor(tmp_path, containers=DeepContainers(deep_script()), deep=True, combo="pi-deepseek-1214-high")
    deep = [c for c in checks if c.name.startswith("deep:")]
    assert deep and all(not c.ok and "level low" in c.detail for c in deep)


def test_doctor_checks_credit_for_the_planned_runs(tmp_path, monkeypatch):
    """OpenRouter holds back the price of the longest reply a request may get, and refuses it without that much credit."""
    monkeypatch.setattr("fg.eval.doctor.openrouter_balance", lambda key: 1.2)
    for combo, runs, ok in (("pi-deepseek-1214", 2, True), ("pi-deepseek-1214", 3, False), ("claude-opus", 1, False)):
        c = next(c for c in run_doctor(tmp_path, combo=combo, runs=runs)[1] if c.name == "credit")
        assert c.ok is ok and "$1.20" in c.detail
    assert "$3.06" in c.detail  # 0.50 for the run and 128,000 tokens at $20 per million

    def down(key):
        raise RuntimeError(f"Bearer {key}")
    monkeypatch.setattr("fg.eval.doctor.openrouter_balance", down)
    c = next(c for c in run_doctor(tmp_path)[1] if c.name == "credit")
    assert not c.ok and KEY not in c.detail


def test_doctor_no_paid_rounds_without_credit(tmp_path, monkeypatch):
    monkeypatch.setattr("fg.eval.doctor.openrouter_balance", lambda key: 0.1)
    fake = DeepContainers(deep_script())
    _, checks = run_doctor(tmp_path, containers=fake, deep=True)
    assert [c.detail for c in checks if c.name.startswith("deep")] == ["not run"]


def run_doctor(tmp_path, env=ENV, containers=None, **kw):
    env_file = tmp_path / ".env"
    if env is not None:
        env_file.write_text(env + "\nFG_OLLAMA_BASE_URL=http://host.containers.internal:11434/v1\n")
    containers = containers or KeyContainers()
    kw.setdefault("runner", Podman())
    checks = doctor(load_config(), lambda: containers, env_file=env_file, runs_dir=tmp_path / "runs", **kw)
    return containers, checks


def test_doctor_reports_each_check(tmp_path):
    containers, checks = run_doctor(tmp_path)
    names = [c.name for c in checks]
    assert names[:2] == [".env", "podman"]
    assert names[2:6] == ["image:agent", "image:keyproxy", "image:egress", "image:scorer"]
    assert names[6] == "image:evidence" and names[7] == "private kit"
    assert {"harness:claude-opus", "harness:pi-deepseek", "key"} <= set(names) and names[-1] == "key"
    assert all(c.ok for c in checks), [c for c in checks if not c.ok]
    # the proxies are started for the key check and always torn down again
    assert ("ensure_run", "doctor") in containers.events and containers.events[-1] == ("teardown_run", "doctor")
    assert ("remove", "fg-doctor-keycheck") in containers.events
    curl = next(e[1] for e in containers.events if e[0] == "exec")
    assert curl[0] == "curl" and curl[-1] == "http://keyproxy/api/v1/key"
    assert containers.spec.env == {} and containers.spec.networks == ["fg-doctor-build"]


def test_doctor_missing_key(tmp_path):
    for env in ("OTHER=1\n", None):
        containers, checks = run_doctor(tmp_path, env=env)
        assert len(checks) == 1 and checks[0].name == ".env" and not checks[0].ok
        assert ".env" in checks[0].fix
        assert containers.events == []


def test_doctor_never_prints_key(tmp_path):
    leaky = KeyContainers(ensure_error=RuntimeError(f"proxy failed with OPENROUTER_API_KEY={KEY}"))
    _, checks = run_doctor(tmp_path, containers=leaky)
    key = next(c for c in checks if c.name == "key")
    assert not key.ok and "***" in key.detail
    assert KEY not in format_checks(checks) and KEY not in json.dumps([c.__dict__ for c in checks])
    _, ok_checks = run_doctor(tmp_path)
    assert KEY not in format_checks(ok_checks)


def test_doctor_image_missing_offers_build_command(tmp_path):
    containers, checks = run_doctor(tmp_path, runner=Podman(fail=["exists"]))
    by = {c.name: c for c in checks}
    for name in ("image:agent", "image:keyproxy", "image:egress", "image:scorer", "image:evidence"):
        assert not by[name].ok and by[name].fix.startswith("podman") and "build" in by[name].fix
    assert "localhost/fg-agent:" in by["image:agent"].detail
    assert by["key"].detail == "not tested" and not by["key"].ok
    assert containers.events == []  # nothing started without the images


def test_doctor_podman_down_skips_dependent_checks(tmp_path):
    containers, checks = run_doctor(tmp_path, runner=Podman(fail=["info"]), deep=True, cleanup=True)
    by = {c.name: c for c in checks}
    assert not by["podman"].ok and not by["image:agent"].ok and not by["key"].ok
    assert not by["deep"].ok and not by["cleanup"].ok
    assert containers.events == []


def test_doctor_key_rejected(tmp_path):
    containers, checks = run_doctor(tmp_path, containers=KeyContainers(code="401"), deep=True)
    key = next(c for c in checks if c.name == "key")
    assert not key.ok and "OpenRouter rejected the key" in key.detail
    assert not next(c for c in checks if c.name == "deep").ok  # no paid rounds on a rejected key
    assert containers.events[-1] == ("teardown_run", "doctor")
    _, other = run_doctor(tmp_path, containers=KeyContainers(code="502"))
    assert "502" in next(c for c in other if c.name == "key").detail


class DeepContainers(FakeContainers):
    """FakeContainers plus the key check's throwaway container, which answers curl with ``code``."""

    def __init__(self, script):
        super().__init__(script)
        self.up: set[str] = set()  # runs whose networks and proxies exist right now

    def ensure_run(self, run_id):
        super().ensure_run(run_id)
        self.up.add(run_id)

    def teardown_run(self, run_id):
        super().teardown_run(run_id)
        self.up.discard(run_id)

    def start(self, spec):
        run = next((r for r in self.up if spec.name.startswith(f"fg-{r}-")), None)
        if run is None:
            raise AssertionError(f"{spec.name} started on a run that is not up (networks gone)")
        super().start(spec)

    def exec(self, name, argv):
        if name.endswith("keycheck"):
            return subprocess.Popen([sys.executable, "-c", "print('200', end='')"], stdout=subprocess.PIPE, text=True)
        return super().exec(name, argv)


def deep_script(fail_for=None):
    def script(name, argv, msg):
        if fail_for and name.endswith(fail_for):
            raise ValueError("bad payload")
        if "combo-pi-" in name:
            return [{"line": e} for e in pi_lines("Working.", 0.02, "sid-p")]
        if "combo-claude-" in name:
            return [{"line": e} for e in claude_lines("Working.", 0.03, "sid-c")]
        return [{"line": e} for e in codex_lines("Working.", {"input_tokens": 1000, "output_tokens": 100}, "sid-x")]
    return script


def test_doctor_deep_one_round_per_combo_and_role(tmp_path):
    fake = DeepContainers(deep_script())
    _, checks = run_doctor(tmp_path, containers=fake, deep=True)
    deep = {c.name: c for c in checks if c.name.startswith("deep:")}
    assert set(deep) == {f"deep:combo-{k}" for k in load_config().combos} | {
        "deep:role-simuser", "deep:role-reviewer"}
    assert all(c.ok and "cost $" in c.detail for c in deep.values()), deep
    roles = {sp.name: sp for sp in fake.started if "keycheck" not in sp.name}
    assert len(roles) == len(deep)
    judge = {n: sp.networks for n, sp in roles.items()}
    assert judge["fg-doctor-role-simuser"] == ["fg-doctor-judge"]
    assert judge["fg-doctor-combo-claude-opus"] == ["fg-doctor-build"]
    stamps = list((tmp_path / "runs" / ".doctor").iterdir())
    assert len(stamps) == 1 and (stamps[0] / "role-reviewer" / "home").is_dir()
    assert fake.running == {} and fake.up == set()  # every container removed, the run torn down again
    assert fake.runs == ["doctor", "doctor"]  # once for the key check, once for the rounds


def test_doctor_deep_prunes_old_runs_and_never_collides(tmp_path):
    old = tmp_path / "runs" / ".doctor"
    for i in range(8):
        (old / f"2020010{i}-000000-000000").mkdir(parents=True)
    _, checks = run_doctor(tmp_path, containers=DeepContainers(deep_script()), deep=True, now=lambda: 1_800_000_000.5)
    assert all(c.ok for c in checks)
    left = sorted(p.name for p in old.iterdir())
    assert len(left) == 5 and left[-1].endswith("-500000")


def test_doctor_deep_error_is_a_failed_check_and_continues(tmp_path):
    fake = DeepContainers(deep_script(fail_for="combo-claude-opus"))
    _, checks = run_doctor(tmp_path, containers=fake, deep=True)
    deep = {c.name: c for c in checks if c.name.startswith("deep:")}
    assert not deep["deep:combo-claude-opus"].ok and "bad payload" in deep["deep:combo-claude-opus"].detail
    assert all(deep[n].ok for n in deep if n != "deep:combo-claude-opus") and len(deep) == len(load_config().combos) + 2
    assert fake.running == {}


def test_doctor_deep_empty_answer_fails(tmp_path):
    def script(name, argv, msg):
        return [{"line": e} for e in claude_lines("", 0.01, "sid-c")] if "claude-opus" in name \
            else deep_script()(name, argv, msg)
    _, checks = run_doctor(tmp_path, containers=DeepContainers(script), deep=True)
    c = next(c for c in checks if c.name == "deep:combo-claude-opus")
    assert not c.ok and "empty answer" in c.detail


def test_doctor_checks_each_provider_pin(tmp_path):
    _, checks = run_doctor(tmp_path)
    pins = {c.name: c for c in checks if c.name.startswith("provider:")}
    assert set(pins) == {f"provider:{r.model}@{r.provider}" for r in load_config().all_roles()
                         if r.backend == "openrouter"}
    assert all(c.ok for c in pins.values())


def test_doctor_checks_only_selected_combo_backend(tmp_path):
    _, checks = run_doctor(tmp_path, combo="pi-glimmer-openrouter")
    names = {c.name for c in checks}
    assert "harness:pi-glimmer-openrouter" in names
    assert "backend:ollama" not in names
    assert "provider:meta/muse-glimmer-1.5@deepinfra/fp4" in names
    assert "provider:openai/gpt-6.2-sol@openai" in names


def test_doctor_fails_a_pin_the_provider_does_not_serve(tmp_path, openrouter):
    openrouter["deepseek/deepseek-v4.1-flash-1017"] = {"deepinfra/fp4": 393216}
    _, checks = run_doctor(tmp_path)
    c = next(c for c in checks if c.name == "provider:deepseek/deepseek-v4.1-flash-1017@deepinfra/fp8")
    assert not c.ok and "deepinfra/fp4" in c.detail and c.fix


def test_doctor_confirms_every_reply_limit_it_will_ask_for(tmp_path):
    _, checks = run_doctor(tmp_path)
    limits = {c.name: c for c in checks if c.name.startswith("limit:")}
    assert "limit:qwen/qwen4-35b-a3b@morph/fp8" in limits and "limit:qwen/qwen4-35b-a3b@deepinfra/fp4" in limits
    assert not any("gpt" in name for name in limits)  # Codex is told no limit
    assert all(c.ok for c in limits.values())


@pytest.mark.parametrize("published,said", [(65536, "65536"), (262144, "262144"), (None, "no reply limit")])
def test_doctor_stops_when_the_published_reply_limit_differs(tmp_path, openrouter, published, said):
    openrouter["qwen/qwen4-35b-a3b"] = {"morph/fp8": published}
    _, checks = run_doctor(tmp_path, combo="pi-qwen4-35b-morph")
    c = next(c for c in checks if c.name == "limit:qwen/qwen4-35b-a3b@morph/fp8")
    assert not c.ok and said in c.detail and "131072" in c.detail and "prices.yaml" in c.fix


def test_doctor_accepts_a_limit_kept_low_on_purpose_but_not_one_too_high(tmp_path, openrouter):
    name = "limit:meta/muse-glimmer-1.5@deepinfra/fp4"
    _, checks = run_doctor(tmp_path, combo="pi-glimmer-openrouter")
    assert next(c for c in checks if c.name == name).ok
    openrouter["meta/muse-glimmer-1.5"] = {"deepinfra/fp4": 4096}
    _, checks = run_doctor(tmp_path, combo="pi-glimmer-openrouter")
    assert not next(c for c in checks if c.name == name).ok


def test_doctor_openrouter_unreachable_fails_pin_checks(tmp_path, monkeypatch):
    def down(model):
        raise OSError("network unreachable")
    monkeypatch.setattr("fg.eval.doctor.openrouter_endpoints", down)
    _, checks = run_doctor(tmp_path)
    pins = [c for c in checks if c.name.startswith("provider:")]
    assert pins and not any(c.ok for c in pins) and "unreachable" in pins[0].detail
    assert checks[-1].name == "key" and checks[-1].ok  # later checks still ran


def test_doctor_fails_a_reasoning_level_the_model_lacks(tmp_path, monkeypatch):
    monkeypatch.setattr("fg.eval.doctor.openrouter_efforts", lambda: {
        "deepseek/deepseek-v4.1-flash-1214": ["low", "max"], "openai/gpt-6.2-sol": ["medium"]})
    _, checks = run_doctor(tmp_path, combo="pi-deepseek-1214-high")
    efforts = {c.name: c for c in checks if c.name.startswith("effort:")}
    bad = efforts.pop("effort:deepseek/deepseek-v4.1-flash-1214@high")
    assert not bad.ok and "low, max" in bad.detail and bad.fix
    assert list(efforts) == ["effort:openai/gpt-6.2-sol@medium"] and all(c.ok for c in efforts.values())


def test_cleanup_requires_confirmation(tmp_path):
    for answer in ("n", "", "yes please", "no"):
        c = KeyContainers()
        c.names = ["fg-x-1-build", "fg-x-1-judge", "fg-x-1-keyproxy"]
        _, checks = run_doctor(tmp_path, containers=c, cleanup=True, confirm=lambda prompt, a=answer: a)
        assert "left in place" in checks[-1].detail and checks[-1].ok, answer
        assert not any(e[0] == "teardown_run" and e[1] == "x-1" for e in c.events)
    c = KeyContainers()
    c.names = ["fg-x-1-build", "fg-x-1-judge", "fg-x-1-keyproxy"]
    prompts = []
    _, checks = run_doctor(tmp_path, containers=c, cleanup=True, confirm=lambda p: prompts.append(p) or "y")
    assert "removed 3" in checks[-1].detail and ("teardown_run", "x-1") in c.events
    assert "fg-x-1-keyproxy" in prompts[0] and "fg run" in prompts[0]


def test_cleanup_tears_down_a_run_left_with_only_its_score_network(tmp_path):
    c = KeyContainers()
    c.names = ["fg-x-2-score"]
    _, checks = run_doctor(tmp_path, containers=c, cleanup=True, confirm=lambda p: "y")
    assert ("teardown_run", "x-2") in c.events


# -- CLI ---------------------------------------------------------------------------------------------------


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(fg, "ROOT", tmp_path)
    (tmp_path / ".env").write_text(ENV)
    monkeypatch.setattr(cli, "_containers", lambda cfg, combo: object())
    monkeypatch.setattr(subprocess, "run", Podman())  # every image exists
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: True)
    calls = []

    def fake_pipeline(ctx, from_step=None):
        calls.append((ctx.combo, ctx.n, from_step))
        ctx.state["done"] = True
        ctx.save()
        ctx.update_meta(task_version=TASK_VERSION)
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
    (d / "meta.yaml").write_text(yaml.safe_dump({"task_version": TASK_VERSION}))
    return d


def test_run_refuses_unknown_combo(runs, capsys):
    root, calls = runs
    assert cli.main(["run", "--combo", "nope"]) == 2
    assert calls == []


def test_run_refuses_unknown_harness(runs, monkeypatch, capsys):
    root, calls = runs
    monkeypatch.setattr("fg.eval.doctor.ADAPTERS", {"codex": object()})
    assert cli.main(["run", "--combo", "claude-opus"]) == 2
    assert "no adapter" in capsys.readouterr().err and calls == []


def test_run_refuses_without_key(runs, tmp_path, capsys):
    root, calls = runs
    (tmp_path / ".env").write_text("OTHER=1\n")
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 2
    assert "OPENROUTER_API_KEY" in capsys.readouterr().err and calls == []
    d = seed(root, "claude-opus", 1)
    assert cli.main(["run-step", str(d), "build"]) == 2 and calls == []


def test_run_refuses_without_images(runs, monkeypatch, capsys):
    root, calls = runs
    seed(root, "claude-opus", 1)
    monkeypatch.setattr(subprocess, "run", Podman(fail=["exists"]))
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: False)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 2
    err = capsys.readouterr().err
    assert "agent" in err and "scorer" in err and "evidence" in err and "images build" in err
    assert calls == []  # neither the unfinished run nor a new one was started
    d = root / "claude-opus" / "1"
    assert cli.main(["run-step", str(d), "build"]) == 2
    assert "images build" in capsys.readouterr().err and calls == []


def test_run_resumes_unfinished_first(runs):
    root, calls = runs
    seed(root, "claude-opus", 1)
    seed(root, "claude-opus", 2, done=True)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "2"]) == 0
    assert [(c, n) for c, n, _ in calls] == [("claude-opus", 1), ("claude-opus", 3), ("claude-opus", 4)]


def test_run_shows_stage_progress_separately_from_scorer_json(runs, monkeypatch, capsys):
    root, _ = runs
    run_dir = seed(root, "pi-deepseek-1214", 9, steps=("design",))
    state = pipeline.load_state(run_dir)
    state["steps"]["build"] = {"status": "running"}
    pipeline.atomic_write(run_dir / "state.json", json.dumps(state))
    prefix = "run pi-deepseek-1214/9"

    def score_build(ctx):
        progress = capsys.readouterr()
        assert progress.err.splitlines()[:2] == [
            f"{prefix} setting up containers",
            f"{prefix} [2/11] build resuming",
        ]
        assert f"{prefix} [3/11] score-build starting" in progress.err
        assert progress.out.strip() == prefix
        print('{"total": 82, "passed": 80}')
        ctx.state["not_scored"] = True

    handlers = {step: lambda ctx: None for step in pipeline.STEPS}
    handlers["score-build"] = score_build
    monkeypatch.setattr(pipeline.steps, "STEP_FUNCS", handlers)
    monkeypatch.setattr(pipeline, "run_pipeline", run_pipeline)
    monkeypatch.setattr(cli, "_containers", lambda cfg, combo: KeyContainers())

    assert cli.main(["run", "--combo", "pi-deepseek-1214", "--runs", "0"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out.splitlines()[0]) == {"total": 82, "passed": 80}
    assert "[3/11] score-build finished (" in output.err
    assert "[4/11] CR1 skipped" in output.err
    assert "score-build" not in output.out


def test_run_podman_unavailable_exits_1_resumable(runs, monkeypatch, capsys):
    def boom(ctx, from_step=None):
        raise PodmanUnavailable("gone")
    monkeypatch.setattr(pipeline, "run_pipeline", boom)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 1
    assert "resumable" in capsys.readouterr().err


def test_run_scorer_unavailable_stops_the_batch_resumable(runs, monkeypatch, capsys):
    def boom(ctx, from_step=None):
        raise scorer.ScorerUnavailable("podman exited 125")
    monkeypatch.setattr(pipeline, "run_pipeline", boom)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == cli.STOP_BATCH
    err = capsys.readouterr().err
    assert "125" in err and "resumable" in err


def test_run_step_refusals_with_new_step_names(runs, capsys):
    root, calls = runs
    d = seed(root, "claude-opus", 1, steps=("build", "score-build", "CR1"))
    assert cli.main(["run-step", str(d), "CR1"]) == 2
    assert cli.main(["run-step", str(d), "build"]) == 2  # a later step is done
    assert "--force" in capsys.readouterr().err
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "0", "--from-step", "score-build"]) == 2
    assert cli.main(["run", "--combo", "claude-opus", "--from-step", "fetch"]) == 2  # no fetch step any more
    assert cli.main(["run-step", str(d), "fetch", "--force"]) == 2
    assert calls == []
    assert cli.main(["run-step", str(d), "CR2"]) == 0
    assert cli.main(["run-step", str(d), "CR1", "--force"]) == 0
    assert calls == [("claude-opus", 1, "CR2"), ("claude-opus", 1, "CR1")]


def test_rerunning_design_warns_it_resets_work_main(runs, capsys):
    root, calls = runs
    d = seed(root, "claude-opus", 1)
    assert cli.main(["run-step", str(d), "design"]) == 0
    assert "work/main" in capsys.readouterr().err and calls == [("claude-opus", 1, "design")]


def test_run_step_unknown_step(runs):
    root, _ = runs
    d = seed(root, "claude-opus", 1)
    assert cli.main(["run-step", str(d), "bogus"]) == 2


def test_images_build_builds_only_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fg, "ROOT", tmp_path)
    built = []

    def run(argv, **kw):
        if "build" in argv:
            built.append(argv)
            return subprocess.CompletedProcess(argv, 0)
        tag = argv[-1]
        return subprocess.CompletedProcess(argv, 1 if tag.startswith("localhost/fg-egress:") else 0)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: True)
    assert cli.main(["images", "build"]) == 0
    assert len(built) == 1 and images.image_tag("egress") in built[0]
    assert "build" in capsys.readouterr().out
    built.clear()
    assert cli.main(["images", "build", "--only", "agent"]) == 0  # named: built even though present
    assert len(built) == 1 and images.image_tag("agent") in built[0]


def test_images_build_fails_when_a_build_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(fg, "ROOT", tmp_path)
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1 if "build" in argv or "exists" in argv else 0))
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: False)
    assert cli.main(["images", "build", "--only", "scorer"]) == 1
    assert cli.main(["images", "build"]) == 1


def test_doctor_cli_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("fg.eval.doctor.ROOT", tmp_path)
    monkeypatch.setattr(fg, "ROOT", tmp_path)
    (tmp_path / ".env").write_text(ENV)
    monkeypatch.setattr(subprocess, "run", Podman(fail=["exists"]))
    monkeypatch.setattr(scorer, "image_exists", lambda connection, runner=None: False)
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] image:agent" in out and "fix: podman" in out and KEY not in out


def test_doctor_prints_repo_relative_paths(tmp_path):
    """Doctor's output is pasted into docs: paths inside the repo print relative to it (no host home folder)."""
    from fg import ROOT
    from fg.eval.doctor import shown
    assert shown(ROOT / ".env") == ".env" and shown(ROOT / "kit" / "private") == "kit/private"
    assert shown(tmp_path / ".env") == str(tmp_path / ".env")  # outside the repo: as given
    _, checks = run_doctor(tmp_path)
    assert next(c for c in checks if c.name == "private kit").detail == "kit/private present, task version 2"
    assert str(ROOT) not in format_checks(checks)
    assert fg.PRIVATE_MISSING.startswith("kit/private is missing")


def test_run_stops_the_batch_at_a_crash_or_an_invalid_run(runs, monkeypatch, capsys):
    root, _ = runs
    started = []

    def crash(ctx, from_step=None):
        started.append(ctx.n)
        raise pipeline.StepCrashed("claude-opus-1: design crashed: upstream timeout")
    monkeypatch.setattr(pipeline, "run_pipeline", crash)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "3"]) == cli.STOP_BATCH == 3
    assert started == [1] and "upstream timeout" in capsys.readouterr().err

    def wrong_provider(ctx, from_step=None):
        started.append(ctx.n)
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        (ctx.run_dir / "meta.yaml").write_text("served_mismatch: [build]\n")
        return {"done": True}
    monkeypatch.setattr(pipeline, "run_pipeline", wrong_provider)
    started.clear()
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "3"]) == 3
    assert len(started) == 1 and "wrong provider" in capsys.readouterr().err


def test_run_refuses_to_start_without_credit(runs, monkeypatch, capsys):
    _, calls = runs
    monkeypatch.setattr("fg.eval.doctor.openrouter_balance", lambda key: 1.0)
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "3"]) == 2
    assert "credit" in capsys.readouterr().err and calls == []


def test_run_does_not_resume_a_rejected_run(runs):
    root, calls = runs
    d = seed(root, "claude-opus", 1)
    (d / "review.yaml").write_text("invalid: the model stopped its own session\n")
    assert cli.main(["run", "--combo", "claude-opus", "--runs", "1"]) == 0
    assert [n for _, n, _ in calls] == [2]


@pytest.mark.parametrize("balance,ok", [(0.1, True), (0.0, False)])
def test_a_local_model_needs_no_credit_per_run(tmp_path, monkeypatch, balance, ok):
    """Its requests never reach OpenRouter; the fixed roles still do, which takes an account that is not empty."""
    monkeypatch.setattr("fg.eval.doctor.openrouter_balance", lambda key: balance)
    env = {"OPENROUTER_API_KEY": KEY}
    free = doctor_module.free_checks(load_config(), "pi-glimmer-ollama", env, 10)
    full = run_doctor(tmp_path, combo="pi-glimmer-ollama", runs=10)[1]
    for checks in (free, full):
        assert next(c for c in checks if c.name == "credit").ok is ok
    hosted = doctor_module.free_checks(load_config(), "pi-glimmer-openrouter", env, 10)
    assert not next(c for c in hosted if c.name == "credit").ok
