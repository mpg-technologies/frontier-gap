"""Record one live two-round session per harness through the kit's Podman layer and key proxy (costs cents).

    uv run python -m scripts.record_harness_fixtures [claude_code] [pi] [codex]
    uv run python -m scripts.record_harness_fixtures --rescrub RAW_DIR   # re-scrub saved raw output, no model calls

Each harness runs in its own long-running agent container (`podman run -d`, idle); round 1 and the resumed round 2
are `podman exec` calls into it. Raw stdout goes to a temporary folder outside the repo; the scrubbed lines go to
tests/fixtures/harness/<harness>.jsonl, each round preceded by a marker line {"fg_fixture": {"round": N, "argv": [...]}}.
Needs .env with OPENROUTER_API_KEY (it reaches only the key-proxy container) and the agent/keyproxy/egress images.
"""
from __future__ import annotations

import argparse
import getpass
import json
import re
import sys
import tempfile
from pathlib import Path

import yaml

import fg
from fg.eval.config import read_env
from fg.eval.redact import scrub_obj
from fg.harness import images
from fg.harness.containers import AGENT_ENV_BUILD, Podman, build_network
from fg.harness.types import ContainerSpec

RUN_ID = "fixtures"
OUT = fg.ROOT / "tests" / "fixtures" / "harness"
ROUND_1 = "Create hello.txt containing the word kiwi, then reply DONE."
ROUND_2 = "What word did you write? Reply with the word only."
KEYPROXY = "http://keyproxy/api/v1"
TIMEOUT_S = 300

CLAUDE_MODEL = "anthropic/claude-opus-5.5"
PI_MODEL = "deepseek/deepseek-v4.1-flash-1017"
CODEX_MODEL = "openai/gpt-6.2-sol"
PI_SESSIONS = "/home/agent/.pi/sessions"


def _pi_models() -> dict:
    prices = yaml.safe_load((fg.KIT / "eval" / "prices.yaml").read_text())[PI_MODEL]
    return {"providers": {"openrouter": {
        "baseUrl": KEYPROXY, "apiKey": "dummy", "api": "openai-completions",
        "models": [{
            "id": PI_MODEL, "name": PI_MODEL, "reasoning": True,
            "contextWindow": prices["context_window"], "maxTokens": prices["max_tokens"]["deepinfra/fp8"],
            "cost": {"input": prices["input"], "output": prices["output"],
                     "cacheRead": prices.get("cache_read", prices["input"]),
                     "cacheWrite": prices.get("cache_write", prices["input"])},
            "compat": {"openRouterRouting": {"only": ["deepinfra/fp8"], "allow_fallbacks": False}},
        }],
    }}}


CODEX_CONFIG = f"""\
model = "{CODEX_MODEL}"
model_provider = "openrouter"
model_reasoning_effort = "medium"
web_search = "disabled"
sandbox_mode = "danger-full-access"
approval_policy = "never"
check_for_update_on_startup = false

[model_providers.openrouter]
name = "OpenRouter"
base_url = "{KEYPROXY}"
env_key = "OPENROUTER_API_KEY"
wire_api = "responses"
"""


def setup(harness: str, home: Path) -> dict[str, str]:
    """Write the harness's config into the home folder; return the container env (dummy keys only)."""
    env = dict(AGENT_ENV_BUILD)
    if harness == "claude_code":
        env |= {"ANTHROPIC_BASE_URL": "http://keyproxy/api", "ANTHROPIC_AUTH_TOKEN": "dummy", "ANTHROPIC_API_KEY": "",
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    elif harness == "pi":
        (home / ".pi" / "agent").mkdir(parents=True)
        (home / ".pi" / "agent" / "models.json").write_text(json.dumps(_pi_models(), indent=2))
        env |= {"PI_OFFLINE": "1"}
    elif harness == "codex":
        (home / ".codex").mkdir(parents=True)
        (home / ".codex" / "config.toml").write_text(CODEX_CONFIG)
        env |= {"OPENROUTER_API_KEY": "dummy"}
    return env


def argv(harness: str, message: str, session_id: str | None) -> list[str]:
    if harness == "claude_code":
        return ["claude", "-p", message, "--output-format", "stream-json", "--verbose", "--model", CLAUDE_MODEL,
                "--permission-mode", "bypassPermissions", *(["--resume", session_id] if session_id else [])]
    if harness == "pi":
        return ["pi", "-p", "--mode", "json", "--provider", "openrouter", "--model", PI_MODEL,
                "--session-dir", PI_SESSIONS, *(["--session", session_id] if session_id else []), message]
    if harness == "codex":
        if session_id:
            return ["codex", "exec", "resume", "--json", "--skip-git-repo-check", session_id, message]
        return ["codex", "exec", "--json", "--skip-git-repo-check", message]
    raise ValueError(harness)


def session_id(harness: str, lines: list[str]) -> str | None:
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if harness == "claude_code" and ev.get("type") == "system" and ev.get("session_id"):
            return ev["session_id"]
        if harness == "pi" and ev.get("type") == "session" and ev.get("id"):
            return ev["id"]
        if harness == "codex" and ev.get("type") == "thread.started":
            return ev["thread_id"]
    return None


def record(podman: Podman, harness: str, root: Path) -> list[tuple[list[str], list[str]]]:
    home, work = root / harness / "home", root / harness / "work"
    home.mkdir(parents=True)
    work.mkdir(parents=True)
    env = setup(harness, home)
    name = f"fg-{RUN_ID}-{harness.replace('_', '-')}"
    podman.start(ContainerSpec(name, images.image_tag("agent"), {home: "/home/agent", work: "/work"}, env,
                               [build_network(RUN_ID)]))
    rounds, sid = [], None
    try:
        for n, message in enumerate((ROUND_1, ROUND_2), 1):
            cmd = argv(harness, message, sid)
            proc = podman.exec(name, cmd)
            out, err = proc.communicate(timeout=TIMEOUT_S)
            lines = out.splitlines()
            (root / f"{harness}.round{n}.stderr").write_text(err)
            print(f"{harness} round {n}: exit {proc.returncode}, {len(lines)} lines", file=sys.stderr)
            rounds.append((cmd, lines))
            sid = sid or session_id(harness, lines)
            if sid is None:
                raise RuntimeError(f"{harness}: no session id in round {n}; stderr in {root}")
        hello = work / "hello.txt"
        print(f"{harness}: hello.txt = {hello.read_text().strip()!r}" if hello.is_file()
              else f"{harness}: hello.txt missing", file=sys.stderr)
    finally:
        podman.remove(name)
    return rounds


def write_raw(root: Path, harness: str, rounds: list[tuple[list[str], list[str]]]) -> Path:
    raw = root / f"{harness}.raw.jsonl"
    with raw.open("w") as f:
        for n, (cmd, lines) in enumerate(rounds, 1):
            f.write(json.dumps({"fg_fixture": {"round": n, "argv": cmd}}) + "\n")
            f.writelines(line + "\n" for line in lines)
    return raw


# Request / generation / message ids the providers mint per call: replaced with stable numbered placeholders.
_IDS = re.compile(r"\b(gen-[0-9]+-[A-Za-z0-9]+|msg_[A-Za-z0-9]{16,}|req_[A-Za-z0-9]{16,}|resp_[A-Za-z0-9]{16,}"
                  r"|chatcmpl-[A-Za-z0-9-]{8,}|toolu_[A-Za-z0-9]{16,}|call_[A-Za-z0-9]{16,}|rs_[A-Za-z0-9]{16,})\b")


def scrub_text(text: str, host_paths: list[str]) -> str:
    """Scrub secrets (fg.eval.redact), host paths and the host user name, and per-request ids, in a JSONL text."""
    out = []
    for line in text.splitlines():
        line = json.dumps(scrub_obj(json.loads(line))[0], ensure_ascii=False, separators=(",", ":"))
        out.append(line)
    text = "\n".join(out) + "\n"
    for p in sorted(host_paths, key=len, reverse=True):
        text = text.replace(p, "/HOST")
    text = text.replace(getpass.getuser(), "HOSTUSER")
    seen: dict[str, str] = {}

    def stable(m: re.Match) -> str:
        v = m.group(0)
        if v not in seen:
            prefix = re.match(r"[a-z]+[-_]", v).group(0)
            seen[v] = f"{prefix}fixture{len(seen) + 1:04d}"
        return seen[v]
    return _IDS.sub(stable, text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("harnesses", nargs="*", default=["claude_code", "pi", "codex"])
    ap.add_argument("--rescrub", type=Path, help="re-scrub <harness>.raw.jsonl files in this folder")
    a = ap.parse_args()
    host_paths = [str(Path.home()), str(fg.ROOT), tempfile.gettempdir(), str(Path(tempfile.gettempdir()).resolve())]
    OUT.mkdir(parents=True, exist_ok=True)
    if a.rescrub:
        for h in a.harnesses:
            raw = a.rescrub / f"{h}.raw.jsonl"
            if raw.is_file():
                (OUT / f"{h}.jsonl").write_text(scrub_text(raw.read_text(), host_paths + [str(a.rescrub)]))
        return 0
    connection = read_env(fg.ROOT / ".env").get("FG_PODMAN_CONNECTION")
    podman = Podman(connection, fg.ROOT / ".env")
    root = Path(tempfile.mkdtemp(prefix="fg-fixtures-"))
    print(f"raw output in {root}", file=sys.stderr)
    try:
        podman.ensure_run(RUN_ID)
        for h in a.harnesses:
            raw = write_raw(root, h, record(podman, h, root))
            (OUT / f"{h}.jsonl").write_text(scrub_text(raw.read_text(), host_paths + [str(root)]))
    finally:
        podman.teardown_run(RUN_ID)
    return 0


if __name__ == "__main__":
    sys.exit(main())
