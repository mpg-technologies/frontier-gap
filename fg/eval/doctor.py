"""Preflight for stage 2: every check reports pass/fail and, on failure, a fix hint."""
from __future__ import annotations

import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import httpx

from fg import PRIVATE, PRIVATE_MISSING, ROOT, has_private
from fg.eval import scorer
from fg.eval.config import KitConfig, Price, Role, read_env, reply_limit, route_limit
from fg.eval.served import SESSION_FILES, UNCONFIRMED, json_values, served_by
from fg.harness import images
from fg.harness.adapters import ADAPTERS
from fg.harness.containers import backend_proxy_env, build_network
from fg.harness.session import Harness
from fg.harness.types import ContainerSpec, RoundBudget, Session
from fg.run_artifacts import TASK_VERSION

DEEP_PROMPT = "Reply with one short sentence to confirm you are working."
KEY_RUN = "doctor"  # the run id of the key check's and --deep's throwaway containers
DEEP_MINUTES = 5
DEEP_MAX_COST_USD = 0.50
DEEP_KEEP = 5  # newest runs/.doctor/* folders kept


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str | None = None


def shown(path: Path) -> str:
    """A path as doctor prints it: relative to the repo when inside it, so pasted output names no host folders."""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def harness_fix(harness: str) -> str:
    return f"{harness} has no adapter in fg/harness/adapters; pick one of {', '.join(sorted(ADAPTERS))}"


def harness_available(role: Role) -> bool:
    return role.harness in ADAPTERS


OPENROUTER_ENDPOINTS = "https://openrouter.ai/api/v1/models/{model}/endpoints"


def openrouter_endpoints(model: str) -> dict[str, int | None]:
    """The provider tags (e.g. deepinfra/fp8) OpenRouter lists for a model, each with the longest reply it publishes;
    public, no key needed."""
    r = httpx.get(OPENROUTER_ENDPOINTS.format(model=model), timeout=20)
    r.raise_for_status()
    return {e.get("tag") or e.get("provider_name"): e.get("max_completion_tokens")
            for e in (r.json().get("data") or {}).get("endpoints", [])}


def _limit_check(role: Role, prices: dict[str, Price], published: int | None) -> Check:
    """The reply limit in prices.yaml must be the one the provider publishes, or below it on purpose."""
    ours = route_limit(role, prices)
    ok = published is not None and (ours == published or prices[role.model].lower_limit and ours < published)
    says = f"publishes {published}" if published is not None else "publishes no reply limit"
    return Check(f"limit:{role.model}@{role.provider}", ok, f"prices.yaml has {ours}, {role.provider} {says}",
                 None if ok else "update max_tokens in kit/eval/prices.yaml, or pick another provider. A new limit is a "
                                 "new setup: its runs cannot be mixed with earlier ones")


def _provider_checks(roles: list[Role], prices: dict[str, Price]) -> list[Check]:
    """Each pinned provider must serve its model, or every request to it fails (fallbacks are off), and allow the reply
    limit we ask for."""
    checks = []
    limited = {(r.model, r.provider): r for r in roles if reply_limit(r, prices)}
    pins = sorted({(r.model, r.provider) for r in roles if r.backend == "openrouter" and r.provider})
    for model, provider in pins:
        name = f"provider:{model}@{provider}"
        try:
            tags = openrouter_endpoints(model)
        except (OSError, httpx.HTTPError, ValueError) as e:
            checks.append(Check(name, False, f"could not read OpenRouter's endpoint list: {e}"[:300],
                                "check network access to openrouter.ai"))
            continue
        ok = provider in tags
        checks.append(Check(name, ok, f"{provider} serves {model}" if ok else
                            f"{provider} does not serve {model}; OpenRouter lists: {', '.join(tags) or 'none'}",
                            None if ok else "pick a listed provider in kit/eval/combos.yaml"))
        if ok and (model, provider) in limited:
            checks.append(_limit_check(limited[model, provider], prices, tags[provider]))
    return checks


OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"


def openrouter_efforts() -> dict[str, list[str]]:
    """The reasoning levels OpenRouter lists per model; public, no key needed."""
    r = httpx.get(OPENROUTER_MODELS, timeout=20)
    r.raise_for_status()
    return {m["id"]: (m.get("reasoning") or {}).get("supported_efforts") or [] for m in r.json().get("data") or []}


def _effort_checks(roles: list[Role]) -> list[Check]:
    """A set reasoning_effort must be a level the model has: OpenRouter accepts others and quietly runs a different one."""
    wanted = sorted({(r.model, r.reasoning_effort) for r in roles if r.backend == "openrouter" and r.reasoning_effort})
    if not wanted:
        return []
    try:
        listed = openrouter_efforts()
    except (OSError, httpx.HTTPError, ValueError) as e:
        return [Check("effort", False, f"could not read OpenRouter's model list: {e}"[:300],
                      "check network access to openrouter.ai")]
    checks = []
    for model, effort in wanted:
        levels = listed.get(model) or []
        ok = effort in levels
        checks.append(Check(f"effort:{model}@{effort}", ok, f"{model} supports {effort}" if ok else
                            f"{model} does not list {effort}; OpenRouter lists: {', '.join(levels) or 'none'}",
                            None if ok else "pick a listed reasoning_effort in kit/eval/combos.yaml"))
    return checks


OPENROUTER_CREDITS = "https://openrouter.ai/api/v1/credits"
RUN_CREDIT_USD = 0.50  # set aside per run for the tested model; the dearest open-model run so far cost $0.42


def openrouter_balance(key: str) -> float:
    r = httpx.get(OPENROUTER_CREDITS, headers={"Authorization": f"Bearer {key}"}, timeout=20)
    r.raise_for_status()
    data = r.json()["data"]
    return float(data["total_credits"]) - float(data["total_usage"])


def _credit_check(key: str, runs: int, builders: Iterable[Role], prices: dict[str, Price]) -> Check:
    """Enough OpenRouter credit for the runs. A model on another backend spends none, but the simulated user and
    reviewer still go through OpenRouter, which must not be empty. Keys of your own at a provider (BYOK) bill there: --deep tests those."""
    paid = [r for r in builders if r.backend == "openrouter"]
    # OpenRouter holds the price of the longest reply a request asks for, and refuses the request without that much credit.
    held = max(((reply_limit(r, prices) or 0) * prices[r.model].output / 1e6 for r in paid if r.model in prices), default=0)
    need = RUN_CREDIT_USD * runs + held if paid else 0
    try:
        left = openrouter_balance(key)
    except Exception as e:  # an httpx error can quote the request: give its type only
        return Check("credit", False, f"could not read the OpenRouter balance ({type(e).__name__})",
                     "check network access to openrouter.ai and that the key may read credits")
    ok = left >= need and left > 0
    return Check("credit", ok, f"${left:.2f} left; {runs} run(s) need about ${need:.2f}, ${held:.2f} of it held for one reply",
                 None if ok else "add credit at openrouter.ai/settings/credits or run fewer")


LOOKUP_TRIES, LOOKUP_WAIT_S = 4, 15.0  # OpenRouter can take a minute or more to record who served a request
EFFORT_KEYS = {"pi": "thinkingLevel", "codex": "effort", "claude-code": "effort"}


def _route_problem(role: Role, home: Path, key: str) -> str | None:
    """What the finished round shows went wrong with the provider pin or the reasoning level, or None."""
    for attempt in range(LOOKUP_TRIES):
        if attempt:
            time.sleep(LOOKUP_WAIT_S)
        served, mismatch = served_by({"round": (role, home)}, key)
        if served["round"] != UNCONFIRMED:
            break
    if mismatch:
        return f"served by {', '.join(served['round'])}, not {role.provider}"
    if role.backend == "openrouter" and role.provider and served["round"] == UNCONFIRMED:
        return "OpenRouter has no record of which provider served it"
    if role.reasoning_effort:
        folder = SESSION_FILES[role.harness][0]
        sent = {v for p in (home / folder).rglob("*.jsonl") for line in p.read_text(errors="replace").splitlines()
                for v in json_values(line, EFFORT_KEYS[role.harness]) if isinstance(v, str)}
        want = "off" if role.harness == "pi" and role.reasoning_effort == "none" else role.reasoning_effort
        if sent and sent != {want}:
            return f"ran at reasoning level {', '.join(sorted(sent))}, not {want}"
        if not sent and role.harness != "claude-code":  # Claude Code does not always record it
            return "the session does not record its reasoning level"
    return None


def _backend_checks(cfg: KitConfig, combo: str | None, env: dict[str, str]) -> list[Check]:
    checks = []
    for name, backend in cfg.backends_for(combo).items():
        try:
            backend_proxy_env({name: backend}, env)
        except ValueError as e:
            checks.append(Check(f"backend:{name}", False, str(e)))
        else:
            checks.append(Check(f"backend:{name}", True, f"{backend.base_url_env} is configured"))
    return checks


def _env_check(env: dict[str, str], env_file: Path) -> Check:
    if not env_file.is_file():
        return Check(".env", False, f"{shown(env_file)} not found",
                     f"create {shown(env_file)} with OPENROUTER_API_KEY")
    if not env.get("OPENROUTER_API_KEY"):
        return Check(".env", False, "missing OPENROUTER_API_KEY", f"add OPENROUTER_API_KEY to {shown(env_file)}")
    return Check(".env", True, f"{shown(env_file)} has OPENROUTER_API_KEY")


def _podman_check(connection: str | None, runner) -> Check:
    try:
        info = runner([*scorer._podman(connection), "info"], capture_output=True)
        ok = info.returncode == 0
        detail = "podman reachable" if ok else f"podman info exited {info.returncode}"
    except OSError as e:
        ok, detail = False, f"podman not runnable: {e}"
    return Check("podman", ok, detail,
                 None if ok else "start the Podman machine (podman machine start) or set FG_PODMAN_CONNECTION")


def _image_checks(connection: str | None, podman_ok: bool, runner) -> list[Check]:
    checks = []
    for name in (*images.IMAGES, "scorer", "evidence"):
        label = f"image:{name}"
        if not podman_ok:
            checks.append(Check(label, False, "not checked: podman is not reachable", "fix the podman check first"))
            continue
        try:
            if name == "scorer":
                built, tag, argv = (scorer.image_exists(connection, runner), scorer.scorer_image(),
                                    scorer.build_argv(connection))
            else:
                built, tag, argv = (images.image_exists(name, connection, runner), images.image_tag(name),
                                    images.build_argv(name, connection))
        except OSError as e:
            checks.append(Check(label, False, f"podman not runnable: {e}", "fix the podman check first"))
            continue
        checks.append(Check(label, built, f"{tag} {'built' if built else 'not built'}",
                            None if built else f"{shlex.join(argv)}  (or: python -m fg images build)"))
    return checks


def _key_check(containers) -> Check:
    """Start the doctor run's proxies and curl the key endpoint from a throwaway agent container."""
    name = "key"
    cname = f"fg-{KEY_RUN}-keycheck"
    try:
        containers.ensure_run(KEY_RUN)
        containers.start(ContainerSpec(cname, images.image_tag("agent"), {}, {}, [build_network(KEY_RUN)]))
        proc = containers.exec(cname, ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "30",
                                       "http://keyproxy/api/v1/key"])
        try:
            out, _ = proc.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return Check(name, False, "the key request timed out", "check that the key proxy container is running")
        code = (out or "").strip()
    except Exception as e:  # a failed check, not a crash: the rest of the report is still useful
        return Check(name, False, f"could not test the key: {type(e).__name__}: {e}"[:300],
                     "run the podman and image checks above first")
    finally:
        try:
            containers.remove(cname)
            containers.teardown_run(KEY_RUN)
        except Exception:
            pass
    if code == "200":
        return Check(name, True, "OpenRouter accepted the key through the proxy")
    if code == "401":
        return Check(name, False, "OpenRouter rejected the key", "put a valid OPENROUTER_API_KEY in .env")
    return Check(name, False, f"key endpoint answered HTTP {code or 'nothing'}",
                 "check network access to openrouter.ai and the egress and key proxies")


def _prune(doctor_dir: Path, keep: int = DEEP_KEEP) -> None:
    """Keep only the newest few --deep run folders; they hold transcripts nobody needs for long."""
    try:
        for d in sorted(p for p in doctor_dir.iterdir() if p.is_dir())[:-keep]:
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def _deep_checks(cfg: KitConfig, combos: dict[str, Role], containers, runs_dir: Path, now, key: str) -> list[Check]:
    """One real round per combo (its builder role) and per fixed role, each in its own session."""
    t = now()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + f"-{int(t % 1 * 1_000_000):06d}"
    base = runs_dir / ".doctor" / stamp
    harness = Harness(containers, cfg.prices, images.image_tag("agent"), now=now)
    cases = [(f"combo-{k}", r, False) for k, r in combos.items()] + \
            [(f"role-{k}", r, True) for k, r in cfg.roles.items()]
    checks = []
    try:
        containers.ensure_run(KEY_RUN)  # the key check tore the run down; rounds need its networks and proxies
        for name, role, judge in cases:
            label = f"deep:{name}"
            s = Session(name, role, base / name / "home", base / name / "work", f"fg-{KEY_RUN}-{name}", KEY_RUN,
                        judge=judge)
            try:
                harness.start(s)
                res = harness.round(s, DEEP_PROMPT, RoundBudget(now() + DEEP_MINUTES * 60, DEEP_MAX_COST_USD),
                                    lambda _id: None)
            except Exception as e:
                checks.append(Check(label, False, f"{type(e).__name__}: {e}"[:300],
                                    "run `fg doctor` without --deep to find the broken part"))
                continue
            finally:
                try:
                    harness.stop(s)
                except Exception:
                    pass
            ok = res.status == "ok" and bool(res.final_text.strip())
            detail = f"{role.harness} {role.model}: {res.status}, cost ${res.session_cost_usd:.4f}"
            if not ok:
                detail += f"; {res.error or 'empty answer'}"[:300]
            else:
                problem = _route_problem(role, s.home, key)
                if problem:
                    ok, detail = False, f"{detail}; {problem}"
            checks.append(Check(label, ok, detail, None if ok else "check the model, provider pin and harness version"))
    except Exception as e:
        checks.append(Check("deep", False, f"could not start the proxies: {type(e).__name__}: {e}"[:300],
                            "run the podman and key checks above first"))
    finally:
        try:
            containers.teardown_run(KEY_RUN)
        except Exception:
            pass
        _prune(runs_dir / ".doctor")
    return checks


def _cleanup_check(containers, confirm) -> Check:
    try:
        names = containers.list_fg()
        if not names:
            return Check("cleanup", True, "no fg- containers or networks found")
        answer = confirm(f"Remove {len(names)} fg- container(s) and network(s) (a running `fg run` using them will be stopped; {', '.join(sorted(names))})? [y/N] ")
        if answer.strip().lower() != "y":
            return Check("cleanup", True, f"{len(names)} left in place")
        run_ids = {n[3:-len(suffix)] for n in names for suffix in ("-build", "-judge", "-score") if n.endswith(suffix)}
        for run_id in sorted(run_ids):
            containers.teardown_run(run_id)
        for n in containers.list_fg():
            containers.remove(n)
        return Check("cleanup", True, f"removed {len(names)}")
    except Exception as e:
        return Check("cleanup", False, f"{type(e).__name__}: {e}"[:300], "check the podman check above")


def free_checks(cfg: KitConfig, combo: str, env: dict[str, str], runs: int) -> list[Check]:
    """What can be checked at no cost before `fg run` starts paying: provider pins, reasoning levels and credit."""
    roles = [cfg.combos[combo], *cfg.roles.values()]
    return [*_provider_checks(roles, cfg.prices), *_effort_checks(roles), _credit_check(env["OPENROUTER_API_KEY"], runs, [cfg.combos[combo]],
                          cfg.prices)]


def doctor(cfg: KitConfig, containers_factory: Callable[[], object], deep: bool = False, cleanup: bool = False,
           confirm: Callable[[str], str] = input, env_file: Path = ROOT / ".env", runner=subprocess.run,
           now: Callable[[], float] = time.time, runs_dir: Path = ROOT / "runs",
           combo: str | None = None, runs: int = 1) -> list[Check]:
    env = read_env(env_file)
    first = _env_check(env, env_file)
    if not first.ok:
        return [first]
    connection = env.get("FG_PODMAN_CONNECTION") or None
    pod = _podman_check(connection, runner)
    image_checks = _image_checks(connection, pod.ok, runner)
    private = has_private()
    checks = [first, pod, *image_checks,
              Check("private kit", private, f"{shown(PRIVATE)} present, task version {TASK_VERSION}" if private else f"{shown(PRIVATE)} missing",
                    None if private else PRIVATE_MISSING)]
    combos = cfg.combos if combo is None else {combo: cfg.combos[combo]}
    for key, role in combos.items():
        ok = harness_available(role)
        checks.append(Check(f"harness:{key}", ok, f"{role.harness} {'has an adapter' if ok else 'is unknown'}",
                            None if ok else harness_fix(role.harness)))
    checks.extend(_provider_checks([*combos.values(), *cfg.roles.values()], cfg.prices))
    checks.extend(_effort_checks([*combos.values(), *cfg.roles.values()]))
    checks.append(_credit_check(env["OPENROUTER_API_KEY"], runs, combos.values(), cfg.prices))
    backend_checks = _backend_checks(cfg, combo, env)
    checks.extend(backend_checks)
    ready = pod.ok and all(c.ok for c in [*image_checks, *backend_checks])
    needs = "Podman, images and backend configuration must pass first"
    key = _key_check(containers_factory()) if ready else Check("key", False, "not tested", needs)
    checks.append(key)
    if deep:
        checks.extend(_deep_checks(cfg, combos, containers_factory(), runs_dir, now,
                                   env["OPENROUTER_API_KEY"]) if key.ok and all(c.ok for c in checks)
                      else [Check("deep", False, "not run", "the checks above must pass first")])
    if cleanup:
        checks.append(_cleanup_check(containers_factory(), confirm) if pod.ok
                      else Check("cleanup", False, "not run", "the podman check must pass first"))
    secret = env["OPENROUTER_API_KEY"]
    for c in checks:  # defence in depth: no check text ever carries the key
        c.detail = c.detail.replace(secret, "***")
        c.fix = c.fix.replace(secret, "***") if c.fix else c.fix
    return checks


def format_checks(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f"[{'ok' if c.ok else 'FAIL'}] {c.name}: {c.detail}")
        if not c.ok and c.fix:
            lines.append(f"       fix: {c.fix}")
    return "\n".join(lines)
