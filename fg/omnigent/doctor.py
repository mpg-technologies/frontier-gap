"""Preflight for stage 2: every check reports pass/fail and, on failure, a fix hint."""
from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

import httpx

from fg import PRIVATE, PRIVATE_MISSING, ROOT, has_private
from fg.omnigent import scorer
from fg.omnigent.client import OmnigentError, OmnigentUnavailable, read_env
from fg.omnigent.config import KitConfig, Role, agent_config
from fg.omnigent.turnloop import last_assistant_text, wait_turn

ENV_KEYS = ("FG_OMNIGENT_URL", "FG_OMNIGENT_CLIENT_ID", "FG_OMNIGENT_CLIENT_SECRET")
# Omnigent has no API to list a sandbox image's harnesses. This mirrors the agent-poc sandbox image
# (localhost/agent-poc-sandbox-host:dev), which bundles Claude Code and Pi. `fg doctor --deep` is the real check.
SANDBOX_HARNESSES = frozenset({"claude-sdk", "pi"})
DEEP_PROMPT = "Reply with one short sentence to confirm you are working."


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str | None = None


def harness_fix(harness: str) -> str:
    if harness == "opencode":
        return "add OpenCode to the agent-poc sandbox image"
    return f"add {harness} to the agent-poc sandbox image"


def harness_available(role: Role) -> bool:
    return role.harness in SANDBOX_HARNESSES


OPENROUTER_ENDPOINTS = "https://openrouter.ai/api/v1/models/{model}/endpoints"


def openrouter_endpoints(model: str) -> list[str]:
    """Provider tags (e.g. deepinfra/fp8) OpenRouter lists for a model; public, no key needed."""
    r = httpx.get(OPENROUTER_ENDPOINTS.format(model=model), timeout=20)
    r.raise_for_status()
    return [e.get("tag") or e.get("provider_name") for e in (r.json().get("data") or {}).get("endpoints", [])]


def _provider_checks(cfg: KitConfig) -> list[Check]:
    """Each pinned provider must serve its model, or every request to it fails (fallbacks are off)."""
    checks = []
    pins = sorted({(r.model, r.provider) for r in cfg.all_roles()})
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
                            None if ok else "pick a listed provider in kit/omnigent/combos.yaml and the matching pin "
                                            "(agent-poc sandbox image for Pi, OpenRouter account for Claude)"))
    return checks


def _env_check(env: dict[str, str], env_file: Path) -> Check:
    if not env_file.is_file():
        return Check(".env", False, f"{env_file} not found",
                     f"create {env_file} with FG_OMNIGENT_CLIENT_ID and FG_OMNIGENT_CLIENT_SECRET "
                     "(FG_OMNIGENT_URL is optional, default http://127.0.0.1:3003; see docs/runbook.md, Stage 2)")
    missing = [k for k in ENV_KEYS[1:] if not env.get(k)]
    if missing:
        return Check(".env", False, f"missing {', '.join(missing)}", f"add {', '.join(missing)} to {env_file}")
    url = env.get("FG_OMNIGENT_URL") or "default http://127.0.0.1:3003 (optional)"
    return Check(".env", True, f"{env_file} has the client id and secret; URL: {url}")


def _guard(name: str, fn, fix: str) -> Check:
    try:
        return fn()
    except (OmnigentError, OmnigentUnavailable, ValueError, KeyError) as e:
        return Check(name, False, f"{type(e).__name__}: {e}"[:300], fix)


def _probe(client, cfg: KitConfig) -> Check:
    base = cfg.combos[cfg.baseline]
    text = agent_config(Role("fg-build-doctor-probe", base.harness, base.model, base.budget))
    aid = client.install_agent(text)
    client.delete_agent(aid, force=True)
    return Check("agent install", True, "probe agent installed and deleted")


def _deep(client, cfg: KitConfig, agents_cache, now, sleep) -> list[Check]:
    from fg.omnigent.pipeline import ensure_agents
    out = []
    try:
        ids = ensure_agents(client, cfg, cache=agents_cache)
    except (OmnigentError, OmnigentUnavailable, ValueError, KeyError) as e:
        return [Check("deep", False, f"could not install agents: {e}"[:300], "run `fg agents sync` and retry")]
    for role in [*cfg.combos.values(), *cfg.roles.values()]:  # a maintainer is its combo's harness and model
        name = f"deep:{role.name}"
        if not harness_available(role):
            out.append(Check(name, False, "skipped: harness unavailable", harness_fix(role.harness)))
            continue
        sid = None
        try:
            sid = client.create_session(ids[role.name], f"fg:doctor:{role.name}")  # held first: always deleted
            client.wait_runner(sid)
            client.send_message(sid, DEEP_PROMPT)
            s = wait_turn(client, sid, 0, now=now, sleep=sleep, timeout_s=300)
            reply = last_assistant_text((s or {}).get("items") or [])
            if reply.strip():
                out.append(Check(name, True, "replied"))
            else:
                err = (s or {}).get("last_task_error") or "no reply within 5 minutes"
                out.append(Check(name, False, str(err)[:300], "check the model routing and provider keys"))
        except (OmnigentError, OmnigentUnavailable, ValueError, KeyError) as e:
            out.append(Check(name, False, f"{type(e).__name__}: {e}"[:300], "check the model routing and provider keys"))
        finally:
            if sid:
                try:
                    client.delete_session(sid)
                except (OmnigentError, OmnigentUnavailable, ValueError, KeyError):
                    pass
    return out


def _cleanup(client, confirm) -> Check:
    stale = [s for s in client.list_sessions() if str(s.get("title") or "").startswith("fg:")]
    if not stale:
        return Check("cleanup", True, "no fg: sessions found")
    for s in stale:
        print(f"  {s['id']}  {s.get('title')}")
    if str(confirm(f"Delete {len(stale)} fg: session(s)? [y/N] ")).strip().lower() != "y":
        return Check("cleanup", True, f"{len(stale)} fg: session(s) left in place")
    for s in stale:
        client.delete_session(s["id"])
    return Check("cleanup", True, f"deleted {len(stale)} fg: session(s)")


def doctor(client_factory, cfg: KitConfig, deep: bool = False, cleanup: bool = False, confirm=input,
           env_file: Path = ROOT / ".env", runner=subprocess.run, agents_cache: Path | None = None,
           now=None, sleep=None) -> list[Check]:
    import time
    now, sleep = now or time.time, sleep or time.sleep
    env = read_env(env_file)
    first = _env_check(env, env_file)
    if not first.ok:
        return [first]
    checks = [first]
    connection = env.get("FG_PODMAN_CONNECTION") or None
    try:
        client = client_factory()
    except (ValueError, OmnigentError, OmnigentUnavailable) as e:
        client = None
        checks.append(Check("token", False, str(e)[:300], "check FG_OMNIGENT_CLIENT_ID and _SECRET in .env"))
    if client is not None:
        checks.append(_guard("token", lambda: (client._auth(), Check("token", True, "client credentials accepted"))[1],
                             "check FG_OMNIGENT_CLIENT_ID/_SECRET and that the machine client is set up on the server"))
    token_ok = checks[-1].ok
    try:
        health = bool(client and client.health())
    except (OmnigentError, OmnigentUnavailable, ValueError):
        health = False
    checks.append(Check("health", health, "/health returned 200" if health else "/health did not return 200",
                        None if health else "start Omnigent and check FG_OMNIGENT_URL in .env"))
    if token_ok and health:
        checks.append(_guard("agent install", lambda: _probe(client, cfg),
                             "check the machine client's account is an active non-admin Member"))
    else:
        checks.append(Check("agent install", False, "skipped: token or health failed", "fix the checks above first"))
    for key, role in cfg.combos.items():
        ok = harness_available(role)
        checks.append(Check(f"harness:{key}", ok, f"{role.harness} {'available' if ok else 'not in the sandbox image'}",
                            None if ok else harness_fix(role.harness)))
    checks.extend(_provider_checks(cfg))
    try:
        info = runner([*scorer._podman(connection), "info"], capture_output=True)
        pod_ok = info.returncode == 0
        pod_detail = "podman reachable" if pod_ok else f"podman info exited {info.returncode}"
    except OSError as e:
        pod_ok, pod_detail = False, f"podman not runnable: {e}"
    checks.append(Check("podman", pod_ok, pod_detail,
                        None if pod_ok else "start the Podman machine (podman machine start) or set FG_PODMAN_CONNECTION"))
    build = shlex.join(scorer.build_argv(connection))
    try:
        img = pod_ok and scorer.image_exists(connection, runner)
    except OSError:
        img = False
    private = has_private()
    checks.append(Check("private kit", private, f"{PRIVATE} present" if private else f"{PRIVATE} missing",
                        None if private else PRIVATE_MISSING))
    checks.append(Check("scorer image", img, scorer.scorer_image() + (" built" if img else " not built"),
                        None if img else build))
    if deep:
        if token_ok and health:
            checks.extend(_deep(client, cfg, agents_cache, now, sleep))
        else:
            checks.append(Check("deep", False, "skipped: token or health failed", "fix the checks above first"))
    if cleanup:
        if client is not None and token_ok:
            checks.append(_guard("cleanup", lambda: _cleanup(client, confirm), "check the token and server"))
        else:
            checks.append(Check("cleanup", False, "skipped: no usable client", "fix the checks above first"))
    return checks


def format_checks(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f"[{'ok' if c.ok else 'FAIL'}] {c.name}: {c.detail}")
        if not c.ok and c.fix:
            lines.append(f"       fix: {c.fix}")
    return "\n".join(lines)
