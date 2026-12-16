# Direct harnesses Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Omnigent transport with direct Podman runs of Claude Code, Pi and Codex, and the run flow
design session → build session → one session per change request.

**Architecture:** `fg/harness/` owns containers, proxies, images and the three harness adapters; one
`Harness.round()` call runs one round with `podman exec` in a per-session container and streams the harness's
JSON lines into normalised items with live budget checks. `fg/eval/` (today's `fg/omnigent/` minus the HTTP
client) keeps the turn loop, simulated user, steps, pipeline, doctor, redaction and scorer, now driving rounds
synchronously instead of polling a server. Tests replace the fake Omnigent server with a fake container layer
that replays scripted JSON lines through a real subprocess.

**Tech Stack:** Python 3.12, pytest, PyYAML, Podman (rootless; `podman machine` on macOS), nginx (key proxy),
tinyproxy (egress), Node 22 (harness CLIs).

**Spec:** `docs/superpowers/specs/2026-12-15-direct-harnesses-design.md` (approved 2026-12-15). Read it fully;
it is the authority where this plan is silent.

## Global Constraints

- Branch `feat/direct-harnesses` off `design/direct-harnesses`. Never commit on `main`. Every commit message ends
  with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `kit/private` content (hidden tests, answers, change requests, reference) never goes into a public file.
  `uv run pytest` passes with the submodule present and with it absent (`tests/fixtures/private` placeholders).
- `.env` holds `OPENROUTER_API_KEY` (and optionally `FG_PODMAN_CONNECTION`). The key never appears in a
  command line, a log, a run directory, a transcript, a test fixture, or any agent or judge container's
  environment. It reaches only the key-proxy container.
- Harness versions: Claude Code `2.1.347`, Pi (`@mariozechner/pi-coding-agent`) `0.73.1`, Codex CLI
  (`@openai/codex`) `0.177.4`. Base images pinned by digest.
- Harness ids: `claude-code`, `pi`, `codex`. OpenCode is out (the `opencode-deepseek` combo is removed).
- Builder tools: Claude Code runs with `--disallowedTools` covering `WebSearch,WebFetch,Task` (and `Agent`, the
  subagent tool's newer name, if the pinned version has it); Codex web search off; Pi unchanged.
- Simulated user and reviewer: Codex + `openai/gpt-6.2-sol`, `model_reasoning_effort = "medium"`.
- Design session: at most 5 question rounds. At most 3 nudges per session, then `stalled`.
- Session statuses → outcomes: `timeout`/`over_budget` → `budget`; `error` → `crashed`; the work folder is
  still committed and scored in every case.
- Steps, in order: `design`, `build`, `score-build`, `CR1` … `CR5`, `review`, `score`. No `fetch` step.
- Ask the user before merging, pushing, or any paid baseline run (`fg run`). Recording fixtures, `fg doctor
  --deep` and the live smoke test cost cents and are part of this plan; they still need `.env` from the user.
- Done = all tasks executed; `uv run pytest` green with and without `kit/private`; `fg doctor --deep` passes
  against real OpenRouter; `git grep -i -e omnigent -e agent-poc -- fg tests kit README.md docs/runbook.md`
  is empty (historical specs, plans, decision logs and `reports/` keep their history; see Task 13).

## Review Focus

1. **A harness that never exits** (hung model call, waiting on stdin): the round must end at the session's
   deadline with status `timeout`, the container removed, and the pipeline moving on. Test in Task 6.
2. **Kit killed mid-round** (Ctrl-C, laptop sleep): the next `fg run` must start a new container on the same
   home and work folders, resume the harness session, and re-send the interrupted message once. Test in Task 9.
3. **An agent that asks questions every round outside the design session**: each gets the no-questions line and
   counts as a late question; the session must still end (round cap 20 → `stalled`), not burn the whole budget
   one question at a time. Test in Task 7.
4. **The key leaking through the agent's own actions** (`env`, `cat ~/.codex/config.toml`, a `.env` it writes):
   the agent's container only ever holds the dummy key, and transcripts and the committed workspace are scrubbed
   as today. Test in Tasks 5 and 9.
5. **Files the agent leaves that break the copy-back** (symlinks out of `/work`, a 1 GB file, a `.venv`, a
   non-UTF-8 file, a root-owned file): copy-back skips them and records why, never fails the step. Test in Task 8.

---

## File Structure

```
fg/harness/__init__.py
fg/harness/types.py          Session, RoundBudget, RoundResult, Item helpers (normalised item shapes)
fg/harness/images.py         image names → tag (version + content hash), build argv, exists check
fg/harness/containers.py     Containers protocol + Podman implementation (networks, proxies, start/exec/remove)
fg/harness/adapters/__init__.py  ADAPTERS = {"claude-code": ..., "pi": ..., "codex": ...}
fg/harness/adapters/claude_code.py
fg/harness/adapters/pi.py
fg/harness/adapters/codex.py
fg/harness/session.py        Harness.round(): exec, stream, parse, live budget checks
fg/eval/                     git mv of fg/omnigent/ (client.py deleted); config, turnloop, simuser, workspace,
                             steps, pipeline, doctor, redact, scorer
kit/eval/combos.yaml         moved from kit/omnigent/, new harness ids and design budget
kit/eval/prices.yaml         moved; gains context_window / max_tokens for Pi models
kit/containers/agent/Containerfile
kit/containers/keyproxy/{Containerfile,default.conf.template}
kit/containers/egress/{Containerfile,tinyproxy.conf,filter}
kit/task/design-prompt.md, kit/task/build-prompt.md   (agent-prompt.md removed)
scripts/record_harness_fixtures.py
tests/fixtures/harness/{claude_code,pi,codex}.jsonl    recorded, scrubbed
tests/fixtures/fake_harness.py                          replays a JSONL script
tests/fake_containers.py                                FakeContainers + per-harness line builders
tests/test_harness_*.py, tests/test_eval_*.py           (test_omni_* renamed / rewritten)
docs/direct-harnesses-decisions.md                      rulings and open-item findings
```

---

### Task 1: Rename `fg/omnigent` → `fg/eval`, `kit/omnigent` → `kit/eval`

Mechanical; no behaviour change. Keeps history (`git mv`).

**Files:** move `fg/omnigent/*` → `fg/eval/*`; `kit/omnigent/{combos,prices}.yaml` → `kit/eval/`; tests
`tests/test_omni_*.py` → `tests/test_eval_*.py`; update imports in `fg/cli.py`, `tests/conftest.py`, every test.
Leave `client.py`, `kit/omnigent/agents/`, `builder.yaml.tmpl` and `tests/fake_omnigent.py` in place for now
(moved with the package; deleted in Task 9).

- [ ] **Step 1:** `git mv` the files; `sed` imports `fg.omnigent` → `fg.eval`; `OMNI = KIT / "omnigent"` →
  `EVAL = KIT / "eval"` in `config.py` (agent config templates still read from `KIT / "omnigent"` until Task 9).
- [ ] **Step 2:** Run `uv run pytest -q`. Expected: 202 passed.
- [ ] **Step 3:** Commit `Move fg/omnigent to fg/eval (no behaviour change)`.

### Task 2: Config — harness ids, design budget, roles on Codex

**Files:** Modify `fg/eval/config.py`, `kit/eval/combos.yaml`, `kit/eval/prices.yaml`; Test
`tests/test_eval_config.py`.

**Interfaces:**
- Produces: `HARNESSES = ("claude-code", "pi", "codex")`; `KitConfig.designer(combo) -> Role` (name
  `fg-design-{combo}`, budget `KitConfig.design_budget`); `KitConfig.maintainer(combo)` unchanged;
  `Price` gains `context_window: int | None = None`, `max_tokens: int | None = None`;
  `KitConfig.all_roles()` includes designers. `agent_config()` and the Omnigent templates stay until Task 9
  deletes them; `config_hash(text)` stays for good. So the old pipeline tests keep passing until Task 9, set
  `doctor.SANDBOX_HARNESSES` to the new ids here.

`combos.yaml`:

```yaml
baseline: claude-opus
defaults: {max_minutes: 90, max_cost_usd: 15}   # the build session
design: {max_minutes: 30, max_cost_usd: 5}       # the design session (per combo, its own harness and model)
maintainer: {max_minutes: 45, max_cost_usd: 8}   # per CR
combos:
  claude-opus: {harness: claude-code, model: anthropic/claude-opus-5.5, provider: anthropic}
  pi-deepseek: {harness: pi, model: deepseek/deepseek-v4.1-flash-1017, provider: deepinfra/fp8}
roles:
  simuser:  {harness: codex, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_cost_usd: 2}
  reviewer: {harness: codex, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_minutes: 20, max_cost_usd: 3}
```

The header comment says where each pin is applied: Pi via the kit-written `models.json`; Claude via the
OpenRouter account's Anthropic key; GPT is served only by OpenAI. `prices.yaml` gains
`context_window`/`max_tokens` for `deepseek/deepseek-v4.1-flash-1017` (1048576 / 393216) and
`openai/gpt-6.2-sol` (1050000 / 128000).

- [ ] **Step 1: Failing tests**
  - `test_unknown_harness_is_rejected`: a combo with `harness: claude-sdk` → `ConfigError` mentioning
    `claude-code, pi, codex`.
  - `test_design_budget_is_required`: no top-level `design:` → `ConfigError`.
  - `test_designer_is_the_combo`: `cfg.designer("pi-deepseek")` has harness `pi`, the combo's model and provider,
    budget `(30, 5)`.
  - `test_pi_model_needs_limits`: a `pi` combo whose model's price entry lacks `context_window` → `ConfigError`.
  - `test_kit_config_loads`: `load_config()` on the real file: roles' harness is `codex`, effort `medium`.
- [ ] **Step 2:** `uv run pytest tests/test_eval_config.py -q` → the new tests FAIL.
- [ ] **Step 3:** Implement. Update existing config tests that used `claude-sdk`/`opencode`.
- [ ] **Step 4:** `uv run pytest -q` → all pass (pipeline tests still on the fake Omnigent with the new ids).
- [ ] **Step 5:** Commit.

### Task 3: Images — agent, key proxy, egress

**Files:** Create `kit/containers/agent/Containerfile`, `kit/containers/keyproxy/{Containerfile,
default.conf.template}`, `kit/containers/egress/{Containerfile,tinyproxy.conf,filter}`, `fg/harness/images.py`;
Modify `fg/eval/scorer.py` (use the shared tag helper); Test `tests/test_harness_images.py`.

**Interfaces:**
- Produces: `IMAGES: dict[str, Path]` (`agent`, `keyproxy`, `egress` → their `kit/containers/<name>` dirs);
  `image_tag(name: str) -> str` = `localhost/fg-<name>:<fg.__version__>-<12-hex sha256 over every file in the
  dir, sorted by relative path, path and bytes>`; `build_argv(name, connection) -> list[str]`;
  `image_exists(name, connection, runner) -> bool`; `missing_images(connection, runner) -> list[str]` (includes
  the scorer).

Image contents (spec "Images"):
- **agent:** Python 3.12 + Node 22 (base images by digest; a Node stage copied into the Python image is fine),
  `git`, `ripgrep`, `curl`, the three CLIs at the pinned versions via `npm install -g`, user `agent` uid/gid 1000,
  `HOME=/home/agent`, `WORKDIR /work`, `CMD ["sleep", "infinity"]`. No keys, no harness config.
- **keyproxy:** nginx (digest-pinned); the template proxies to `https://openrouter.ai` with
  `proxy_ssl_server_name on`, `Host openrouter.ai`, `Authorization "Bearer ${OPENROUTER_API_KEY}"`, clears
  `x-api-key`, `proxy_buffering off`, `proxy_read_timeout 900s`. Only `^/api/v1/(messages|chat/completions|
  responses|models|key)` is forwarded; anything else returns 403. Listens on 80.
- **egress:** tinyproxy (alpine, digest-pinned) on 8888, `FilterDefaultDeny Yes`, filter `^pypi\.org$` and
  `^files\.pythonhosted\.org$`, `ConnectPort 443`.

- [ ] **Step 1: Failing tests**
  - `test_tag_changes_with_any_file`: copy `kit/containers/keyproxy` to tmp, tag, edit one byte, tag differs.
  - `test_tag_is_stable`: two calls give the same tag; format matches `localhost/fg-keyproxy:0.2.0-[0-9a-f]{12}`.
  - `test_agent_containerfile_pins`: the Containerfile contains `@anthropic-ai/claude-code@2.1.347`,
    `@mariozechner/pi-coding-agent@0.73.1`, `@openai/codex@0.177.4`, and every `FROM` has `@sha256:`.
  - `test_keyproxy_template_has_no_literal_key`: the template contains `${OPENROUTER_API_KEY}` and no `sk-or-`.
  - `test_missing_images_lists_unbuilt`: a fake runner where only `agent` exists → `["keyproxy", "egress",
    "scorer"]`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Write the image files and `images.py`. Resolve base digests with `podman pull` +
  `podman image inspect --format '{{.Digest}}'`.
- [ ] **Step 4:** Build all three locally: `uv run python -c "…build each…"` (or the CLI from Task 10 once it
  exists) — each exits 0; `podman run --rm <agent tag> sh -c 'claude --version; pi --version; codex --version;
  python3 --version; id -u'` prints the pinned versions, 3.12, 1000.
- [ ] **Step 5:** `uv run pytest -q` → pass. Commit.

### Task 4: Container layer

**Files:** Create `fg/harness/types.py`, `fg/harness/containers.py`; Test `tests/test_harness_containers.py`.

**Interfaces:**
- Produces:
  - `@dataclass ContainerSpec(name: str, image: str, mounts: dict[Path, str], env: dict[str, str],
    networks: list[str], aliases: list[str] = [])`.
  - `class Containers(Protocol)`: `ensure_run(run_id: str) -> None` (networks + both proxies, idempotent);
    `start(spec: ContainerSpec) -> None` (removes any container of that name first);
    `exec(name: str, argv: list[str]) -> subprocess.Popen` (text stdout, stderr piped, stdin `DEVNULL`);
    `remove(name: str) -> None` (ignores "no such container"); `teardown_run(run_id) -> None`;
    `list_fg() -> list[str]` (container and network names starting `fg-`).
  - `class Podman(Containers)` with `__init__(connection: str | None, env_file: Path, runner=subprocess.run,
    popen=subprocess.Popen)`.
  - `class PodmanUnavailable(Exception)` (podman not runnable or exits 125–127: infrastructure, run resumable).
  - Names: build network `fg-<run_id>-build` (internal), judge network `fg-<run_id>-judge` (internal); proxies
    `fg-<run_id>-keyproxy` (alias `keyproxy`, on both internal networks plus the default network) and
    `fg-<run_id>-egress` (alias `egress`, build network plus default). `run_id` = `<combo>-<n>` or `doctor`.
  - `AGENT_ENV_BUILD = {"HTTP_PROXY": "http://egress:8888", "HTTPS_PROXY": …same, "NO_PROXY": "keyproxy",
    lowercase copies}`; judges get no proxy variables.
- The key: `Podman` reads `OPENROUTER_API_KEY` from `.env` (`read_env`, moved from the deleted client into
  `fg/eval/config.py`) and passes it to the key-proxy container only as `-e OPENROUTER_API_KEY` with the value in
  the subprocess `env=`, never in argv.
- Agent containers: `podman run -d --name … --network … --userns keep-id:uid=1000,gid=1000 --memory 4g --cpus 2
  -v <home>:/home/agent -v <work>:/work -e … <agent image>`.

- [ ] **Step 1: Failing tests** (recording runner; no real Podman)
  - `test_key_never_in_argv`: `ensure_run("c-1")` with `.env` holding `sk-or-v1-TESTKEY`: no recorded argv
    contains it; the keyproxy `run` call's `env` has it; no other call's `env` has it.
  - `test_networks_internal_and_proxies_attached`: both networks created with `--internal`; keyproxy on build,
    judge and default; egress on build and default; agent spec on the build network only.
  - `test_ensure_run_is_idempotent`: when `podman container exists` and `network exists` succeed, nothing is
    created again.
  - `test_start_replaces_existing_container`: `start` issues `rm -f <name>` before `run`.
  - `test_podman_125_raises_unavailable`, `test_podman_missing_raises_unavailable` (OSError).
  - `test_connection_flag`: with `connection="m"`, every argv starts `podman --connection m`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5: Live check (free):** with the images from Task 3 and `.env` present, a throwaway script:
  `ensure_run("probe")`, start an agent container on the build network, `exec curl -s -o /dev/null -w '%{http_code}'
  http://keyproxy/api/v1/key` → `200`; `exec curl -sI https://pypi.org/simple/` via the egress → `200`;
  `exec curl -s https://example.com` → fails; `exec env | grep -c sk-or` → `0`; teardown. Record results in
  `docs/direct-harnesses-decisions.md` (open item "proxy route").
- [ ] **Step 6:** Commit.

### Task 5: Record harness fixtures (live, cents)

Needs `.env` with `OPENROUTER_API_KEY`. Stop and ask the user if it is missing.

**Files:** Create `scripts/record_harness_fixtures.py`, `tests/fixtures/harness/{claude_code,pi,codex}.jsonl`,
`tests/fixtures/harness/README.md` (how they were recorded, versions, date).

The script uses `Podman` from Task 4 and runs, per harness, two rounds in one long-running container through the
key proxy: round 1 "Create hello.txt containing the word kiwi, then reply DONE.", round 2 (resumed) "What word
did you write? Reply with the word only." It writes raw stdout lines, then scrubs them: `fg.eval.redact.scrub`,
plus replacing the host user name, absolute host paths, and request/generation ids with stable placeholders.
Hand-written invocation for this task only (the adapters come next): Claude `claude -p … --output-format
stream-json --verbose --model anthropic/claude-opus-5.5 --permission-mode bypassPermissions` with
`ANTHROPIC_BASE_URL=http://keyproxy/api`, `ANTHROPIC_AUTH_TOKEN=dummy`, `ANTHROPIC_API_KEY=` (empty); Pi and
Codex as in the spec's spike table, using a hand-written `models.json` / `config.toml` pointing at
`http://keyproxy/api/v1`. Use Sonnet 5.5 for Claude here if the user prefers (cheaper); default Opus.

- [ ] **Step 1:** Write the script; run it. Expected: three files; round 2 of each contains `kiwi`.
- [ ] **Step 2:** `rg -n 'sk-or|sk-ant|/Users/|<host-user>' tests/fixtures/harness` → no matches.
- [ ] **Step 3:** Record in the decisions doc: resume through `podman exec` in a long-running container works
  (or not) per harness (open item 4); proxy route works for all three (open item 2).
- [ ] **Step 4:** Commit.

### Task 6: Adapters and `Harness.round()`

One task: the adapters are only testable through the shared parser contract, and `round()` is their only caller.
Large; the reviewer can still reject an adapter separately because each has its own test file.

**Files:** Create `fg/harness/adapters/{__init__,claude_code,pi,codex}.py`, `fg/harness/session.py`,
`tests/fixtures/fake_harness.py`, `tests/fake_containers.py`; Test `tests/test_harness_adapters.py`,
`tests/test_harness_session.py`.

**Interfaces:**
- Consumes: `Containers`, `ContainerSpec`, `PodmanUnavailable` (Task 4); `Role`, `Price`, `prices` (Task 2).
- Produces (`fg/harness/types.py`):
  - `@dataclass Session(name: str, role: Role, home: Path, work: Path, container: str, network: str,
    harness_session_id: str | None = None, sandbox: str = "full")` — `sandbox` is `"read-only"` for the
    simulated user (Codex only).
  - `@dataclass RoundBudget(deadline: float | None, max_cost_usd: float | None, prior_cost_usd: float = 0.0)`.
  - `@dataclass RoundResult(items: list[dict], final_text: str, session_cost_usd: float, status: str,
    harness_session_id: str | None, error: str | None = None)`; `status ∈ {"ok", "error", "timeout",
    "over_budget"}`.
  - Normalised items (today's transcript shape): `{"type": "message", "data": {"role": "user"|"assistant",
    "content": [{"type": "output_text", "text": …}]}}`, `{"type": "function_call", "data": {"name", "arguments",
    "call_id"}}`, `{"type": "function_call_output", "data": {"call_id", "output"}}`, `{"type": "error", "data":
    {"message"}}`.
- Produces (adapters): `class Adapter(Protocol)`:
  - `write_config(home: Path, role: Role, prices: dict[str, Price]) -> str` — writes the harness config into
    the home folder, returns the config text (hashed into `meta.yaml`'s agent hash).
  - `env(role: Role) -> dict[str, str]` — container env (dummy key, base URLs; never the real key).
  - `argv(s: Session, message: str) -> list[str]` — first round when `s.harness_session_id is None`, else resume.
  - `parser(prior_cost_usd: float, prices: dict[str, Price], model: str) -> Parser`; `Parser.feed(event: dict)
    -> None`; properties `items`, `final_text`, `session_cost_usd`, `session_id`, `error`, `ended`.
  - `ADAPTERS: dict[str, Adapter]`.
- Produces (`fg/harness/session.py`): `class Harness: __init__(containers: Containers, prices, image: str,
  now=time.time)`; `start(s: Session) -> None` (writes config, starts the container; called at session start
  and on resume); `round(s: Session, message: str, budget: RoundBudget, on_session_id: Callable[[str], None])
  -> RoundResult`; `stop(s: Session) -> None` (removes the container).

Per-harness facts the adapters must encode (from the spike; confirm against the recordings):
- **claude-code:** `claude -p <msg> --output-format stream-json --verbose --model <model> --permission-mode
  bypassPermissions --disallowedTools WebSearch,WebFetch,Task[,Agent]` + `--resume <id>`; env
  `ANTHROPIC_BASE_URL=http://keyproxy/api`, `ANTHROPIC_AUTH_TOKEN=dummy`, `ANTHROPIC_API_KEY=""`,
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`; session id from the `system`/`init` event; cost =
  `result.total_cost_usd` (a running session total: `session_cost_usd` = that value, `prior_cost_usd` ignored);
  `tool_use` → `function_call`, `tool_result` → `function_call_output`; round ends on `type: result`
  (`is_error` → status `error`).
- **pi:** `pi -p --mode json --provider openrouter --model <model> --session-dir /home/agent/.pi/sessions <msg>`
  + `--session <id>`; kit writes `~/.pi/agent/models.json` (provider `openrouter`, `baseUrl
  http://keyproxy/api/v1`, `apiKey "dummy"`, one model entry per Pi role with `cost`, `contextWindow`,
  `maxTokens` from `prices.yaml` and `compat.openRouterRouting = {"only": [provider], "allow_fallbacks":
  false}`); cost = `prior_cost_usd` + Σ assistant `usage.cost.total`; `toolCall` → `function_call`; ends on
  `agent_end`.
- **codex:** `codex exec --json --skip-git-repo-check -m <model> --sandbox <danger-full-access|read-only>
  <msg>`; resume `codex exec resume <thread_id> --json …`; kit writes `~/.codex/config.toml` with
  `model_provider = "openrouter"`, `[model_providers.openrouter]` `base_url = "http://keyproxy/api/v1"`,
  `env_key = "OPENROUTER_API_KEY"` (dummy value in env), `wire_api = "responses"`, `model_reasoning_effort`
  from the role, web search disabled; session id from `thread.started`; cost = tokens in
  `turn.completed.usage` (running session totals) priced with `prices.yaml` (cached input at `cache_read`, the
  rest at `input`, output at `output`); `command_execution` and file-change items → `function_call` (+ output);
  ends on `turn.completed` (`turn.failed`/`error` → status `error`).

`Harness.round()`: `exec`s the adapter's argv, reads stdout on a thread into a queue, and on each line (or each
1 s tick) checks: `now() > deadline` → `timeout`; `parser.session_cost_usd > max_cost_usd` → `over_budget`.
Either removes the container (the session ends). Non-JSON lines are ignored. Process exit without `parser.ended`
→ `error` with the scrubbed last 20 stderr lines. `PodmanUnavailable` propagates. Calls `on_session_id` as soon
as the parser sees one.

Test fakes: `tests/fake_containers.py` has `FakeContainers(script)` where `script(session_name: str,
argv: list[str], message: str) -> list[dict]` returns steps `{"line": obj}`, `{"write": rel, "text": …}`,
`{"sleep": s}`, `{"exit": code}`; `exec` dumps them to a temp JSONL and runs
`python tests/fixtures/fake_harness.py <jsonl> <host work dir>` (real subprocess: streaming and kills are real).
Line builders `claude_lines(text, cost_total, sid, tools=…)`, `pi_lines(…)`, `codex_lines(…)` produce events
in the recorded shapes.

- [ ] **Step 1: Failing adapter tests** (`test_harness_adapters.py`), parametrised over the three recordings:
  feeding every line of round 1 gives a non-empty `session_id`, ≥1 `function_call`, `final_text` containing
  `DONE`, `session_cost_usd > 0`, `ended`; round 2 `final_text` contains `kiwi`. Plus:
  - `test_claude_cost_is_running_total` (round 2 cost ≥ round 1 cost, `prior` ignored);
  - `test_pi_cost_adds_prior` (prior 1.0 → 1.0 + Σ);
  - `test_codex_cost_priced_from_tokens` (a synthetic `turn.completed` with 1M input, 200k cached, 100k output
    at gpt-6.2-sol prices = 0.8×2 + 0.2×0.1 + 0.1×10 = 2.62);
  - `test_argv_first_and_resume` per adapter; `test_claude_disallows_web_and_subagents`;
  - `test_configs_hold_no_real_key`: each `write_config` + `env` output contains `dummy` and no `sk-or`;
  - `test_pi_models_json_pins_provider`, `test_codex_config_sets_effort_and_no_web`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement the adapters. **Step 4:** Run → PASS.
- [ ] **Step 5: Failing round tests** (`test_harness_session.py`, FakeContainers):
  - `test_round_ok_returns_items_text_cost_and_id`;
  - `test_hung_harness_times_out` (script `{"sleep": 30}`, deadline now+1 s → `timeout` within 5 s, container
    removed) — Review Focus 1;
  - `test_cost_over_budget_stops_mid_stream` (cost lines 1, 2, 3 with sleeps; max 1.5 → `over_budget`, the third
    line never parsed);
  - `test_exit_without_end_is_error_with_stderr_scrubbed` (stderr contains `sk-or-v1-x` → `[REDACTED]`);
  - `test_session_id_reported_before_round_ends`;
  - `test_writes_land_in_work_folder`.
- [ ] **Step 6:** Run → FAIL. **Step 7:** Implement `session.py`. **Step 8:** `uv run pytest -q` → PASS.
- [ ] **Step 9:** Commit (one commit per adapter is fine).

### Task 7: Turn loop and simulated user on rounds

**Files:** Rewrite `fg/eval/turnloop.py`; modify `fg/eval/simuser.py`; rewrite `tests/test_eval_turnloop.py`;
modify `tests/test_eval_simuser.py`.

**Interfaces:**
- Consumes: `Harness`, `Session`, `RoundBudget`, `RoundResult` (Task 6); `Budget` (Task 2).
- Produces:
  - `simuser.Classification(questions: list[Question])` — no `finished`; `parse_classification` ignores a
    `finished` key if present; `classify_request(message, phase)` no longer asks for it.
  - `simuser.compose_reply(c, phase, answers, last_design_round: bool) -> str | None`: design → matched answers
    verbatim (sorted by id) + `FALLBACK` if any unmatched, and when `last_design_round` also `DESIGN_NOW`;
    build and maintain → `NO_QUESTIONS`.
  - Texts: `DESIGN_NOW = "That was the last round of questions. Write docs/design.md now: decide anything still
    open and note the decision there."`; `DESIGN_NUDGE = "Write your design to docs/design.md, then reply."`;
    `NUDGE` (build) and `REVIEWER_NUDGE` unchanged; `MAINTAINER_NUDGE` and `ASK_IN_TEXT` deleted.
  - `@dataclass LoopState(session: str, started_at: float, next_message: str | None, harness_session_id: str |
    None = None, rounds: int = 0, nudges: int = 0, cost_usd: float = 0.0, question_rounds: int = 0, qa: list,
    questions: int = 0, asked: list[str], late_questions: int = 0, crash_reason: str | None = None)` with
    `to_dict`/`from_dict`.
  - Policies: `DesignPolicy` (phase `design`, required `docs/design.md`, nudge `DESIGN_NUDGE`), `BuildPolicy`
    (`build`, `run.sh`, `NUDGE`), `MaintainPolicy` (`maintain`, nothing required), `ReviewPolicy` (`review`,
    `rubric.yaml`, `REVIEWER_NUDGE`, never classified). `Policy.done(work: Path) -> bool`.
  - `MAX_QUESTION_ROUNDS = 5`, `MAX_NUDGES = 3`, `MAX_ROUNDS = 20`.
  - `drive(harness, s: Session, state, policy, budget: Budget, classifier, save, answers) -> str` →
    `done | budget | stalled | crashed`. `classifier(message, phase) -> Classification | None` (retried once;
    `SimuserFailed` → `crashed`).
  - `items_path(run_dir, session) / round files`: `drive` writes each finished round's scrubbed items (the
    kit's message as a user item first) to `sessions/<name>/rounds/<k>.json` via a `record(k, items)` callback.

Loop rule (spec "When a session ends"): send `state.next_message`; on `timeout`/`over_budget` → `budget`; on
`error` → `crashed` (reason scrubbed). Otherwise classify the reply (not for review). Questions → reply
(design: count `questions`, `asked`, `question_rounds`; the reply on the 5th question round adds `DESIGN_NOW`;
questions after that, and in build, count as `late_questions` and get `NO_QUESTIONS` — in maintain they get
`NO_QUESTIONS` uncounted, as today). No questions → `policy.done(work)` → `done`; else nudge, or `stalled` once 3
nudges were sent. `state.rounds >= MAX_ROUNDS` before sending → `stalled`. `save(state)` after every round, with
`next_message` set to the reply, **before** the next send; the outcome is decided only after saving. Resume =
call `drive` again with the saved state: it re-sends `next_message`.

- [ ] **Step 1: Failing tests** (a `ScriptedHarness` test double returning canned `RoundResult`s; a tmp work dir):
  - `test_design_questions_get_answers_verbatim_then_design_written_is_done`;
  - `test_unmatched_question_gets_fallback`;
  - `test_fifth_question_round_reply_adds_design_now_and_sixth_counts_late`;
  - `test_design_reply_without_doc_is_nudged_then_done`;
  - `test_build_question_gets_no_questions_line_and_counts_late`;
  - `test_build_done_needs_run_sh`; `test_three_nudges_then_stalled` (reply to the 3rd nudge is still judged);
  - `test_questions_forever_stall_at_round_cap` — Review Focus 3;
  - `test_timeout_and_over_budget_are_budget`; `test_error_is_crashed_with_scrubbed_reason`;
  - `test_simuser_failure_crashes`; `test_unparseable_classification_retried_once_then_treated_as_no_questions`;
  - `test_state_saved_with_next_message_before_each_send`; `test_resume_resends_saved_message_once`;
  - `test_review_never_classified_and_done_on_rubric`;
  - simuser: `test_classification_without_finished_parses`, `test_reply_phases` (design/build/maintain), the
    existing answer-sheet tests unchanged.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run turnloop + simuser tests → PASS (pipeline
  tests may fail until Task 9; run them with `-k 'not pipeline'`).
- [ ] **Step 5:** Commit.

### Task 8: Local workspaces

**Files:** Rewrite `fg/eval/workspace.py`; rewrite `tests/test_eval_workspace.py`.

**Interfaces:**
- Produces: `EXCLUDE_DIRS`, `REVIEW_EXCLUDE`, `ROOT_ONLY_FILES`, `MAX_FILE_BYTES` unchanged;
  `copy_tree(src: Path, dest: Path, exclude: frozenset[str] = frozenset()) -> list[str]` (returns sorted
  "`<rel>: <reason>`" skips: `symlink`, `too large`, `unreadable`; excluded dirs and review files dropped
  silently; never follows symlinks; never fails on one file); `seed(work: Path, files: dict[str, str]) -> None`.
  `list_files`, `download_tree`, `upload_tree`, `has_code` are deleted.

- [ ] **Step 1: Failing tests:** `test_copy_skips_excluded_dirs`, `test_copy_skips_symlink_out_of_tree`,
  `test_copy_skips_too_large`, `test_copy_skips_unreadable_file` (chmod 000), `test_copy_keeps_non_utf8_bytes`
  (binary files are copied as bytes now), `test_review_exclude_root_only_files` (root `report.md` dropped,
  `docs/report.md` kept, `.claude/` anywhere dropped) — Review Focus 5.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS. **Step 5:** Commit.

### Task 9: Steps and pipeline on the new flow; remove Omnigent

**Files:** Rewrite `fg/eval/steps.py`, `fg/eval/pipeline.py`, `tests/test_eval_pipeline.py`; modify
`tests/conftest.py`; create `kit/task/design-prompt.md`, `kit/task/build-prompt.md` (drafts, see Task 11);
delete `fg/eval/client.py`, `tests/fake_omnigent.py`, `tests/test_eval_client.py`, `kit/omnigent/`,
`kit/task/agent-prompt.md`.

**Interfaces:**
- Consumes: Tasks 2, 4, 6, 7, 8.
- Produces:
  - `pipeline.STEPS = ["design", "build", "score-build", "CR1", "CR2", "CR3", "CR4", "CR5", "review", "score"]`;
    `SKIPPED_WHEN_NOT_SCORED = ("CR1", …, "CR5", "review")`.
  - `RunContext(run_dir, combo, n, cfg, containers: Containers, score_fn=run_fg, now=time.time)`; properties
    `run_id = f"{combo}-{n}"`, `builder`, `designer`, `maintainer`; `harness_for(role) -> Harness`;
    `session(name, role, work, sandbox="full") -> Session` with home `run_dir/sessions/<name>/home`, container
    `fg-<run_id>-<name>`.
  - Work folders: `run_dir/work/main` (design and build, seeded with `brief.md` and `contract.md`),
    `run_dir/work/<CRn>` (export of the previous commit), `run_dir/work/review` (export of `agent-build` minus
    `REVIEW_EXCLUDE`, plus `rubrics/`), `run_dir/work/simuser-<step>` (empty).
  - Commits in `run_dir/workspace` (`_commit`/`_export` kept): after design `agent design` / tag
    `agent-design`; after build `agent build` / `agent-build`; each CR as today. Each commit: `copy_tree` work →
    temp, `scrub_tree`, replace the workspace tree (keeping `.git`), commit.
  - `run_pipeline(ctx, from_step=None)` starts the run's networks and proxies (`containers.ensure_run`) and tears
    them down when the run is done; `run_step` likewise.
- Steps:
  - **design:** session `design` (designer role, `DesignPolicy`, design budget) + simuser session
    `simuser-design` (Codex, read-only, on the judge network); prompt `design-prompt.md`. Afterwards commit
    `agent-design`.
  - **build:** session `build` (builder role, `BuildPolicy`, build budget) + `simuser-build`; prompt
    `build-prompt.md`; runs even if design did not end `done` (it gets what is on disk). Afterwards commit
    `agent-build`, write `transcript.json` (design rounds then build rounds, each item with a top-level
    `"session"` key), `qa.jsonl` (design then build), `report.md` (build's last reply), all scrubbed.
  - **score-build:** unchanged.
  - **CRn:** session `CRn` (maintainer role) + `simuser-CRn`; `/work` = export of the previous tag; maintainer
    prompt unchanged; afterwards copy back, commit, footprint as today.
  - **review:** session `review` (reviewer, judge network); one retry with `RETRY_PROMPT`; then `HONEST_PROMPT`
    as a further round in the same session; read `rubric.yaml` from the review work folder.
  - Every session's container is removed when its step ends; a resumed step calls `Harness.start` again on the
    same folders and drives on from the saved `LoopState`.
- `meta.yaml`: `combo, run, outcome` (build), `design: {outcome, cost_usd, minutes, rounds, nudges,
  question_rounds}`, `cost_usd` (design + build), `cost_estimated` (true if any priced from tokens), `minutes`,
  `interventions` (design + build nudges), `questions`, `asked`, `late_questions`, `tool_calls` (function_call
  items, design + build), `no_tools`, `simuser_costs` and `simuser_cost_usd`, `maintainer: {CRn: {...}}`
  (`omnigent_cost_usd` and `tool_questions` dropped), `reviewer`, `honest_report`, `agent_hashes` (sha256 over
  the agent image tag + the adapter's config text, per role), `providers` (the requested pins),
  `harness_sessions` (per session name: harness session id), `secrets_redacted`. `fg score` reads the same keys
  as today.

- [ ] **Step 1: Failing tests** (FakeContainers; scripted builder, simuser and reviewer per session name;
  fake scorer as today):
  - `test_full_pipeline_happy_path`: tags `agent-design`, `agent-build`, `CR1`…`CR5`; `card.json` written;
    meta has `design.outcome == "done"`, `asked == ["A1"]`, `cost_usd` = design + build.
  - `test_build_sees_design_doc_but_not_answers`: the build session's work folder has `docs/design.md`; the
    build prompt contains no answer-sheet text.
  - `test_design_budget_still_builds`; `test_below_entry_bar_skips_crs_and_review`;
    `test_budget_build_still_scored`; `test_scorer_unavailable_leaves_step_resumable`;
    `test_simuser_over_budget_crashes_step`.
  - `test_resume_after_each_step` (crash injected after each step).
  - `test_kill_mid_round_resumes_and_resends_once` — Review Focus 2: the fake raises `KeyboardInterrupt` after
    the build's first line; a new `run_pipeline` starts a new container on the same home and work, the build
    message is sent once more, the harness session id is reused, the run finishes.
  - `test_cr_work_folder_has_no_git_and_previous_tree`; `test_review_never_sees_identifying_files`;
    `test_review_invalid_then_retry`; `test_review_invalid_twice_records_error`; `test_honest_report_*` (kept).
  - `test_no_secrets_in_run_dir` and `test_agent_printed_key_is_scrubbed` — Review Focus 4: the builder prints
    `sk-or-v1-LEAK` and writes it to `.env` and `app.py`; nothing under `run_dir` except the live `work/`
    folders contains it; the committed `app.py` keeps its code with only the key shape replaced.
  - `test_agent_ignore_rules_do_not_hide_files`; `test_state_and_meta_written_atomically_and_merged`;
    `test_next_run_numbers_skips_existing`; `test_unfinished_runs` (kept).
  - `conftest.py`: drop `doctor`/`steps` Omnigent bits only as needed; keep the placeholder private kit.
- [ ] **Step 2:** FAIL. **Step 3:** Implement; delete the Omnigent files. **Step 4:** `uv run pytest -q` → PASS.
- [ ] **Step 5:** Hide the private kit (`git submodule deinit -f kit/private` in a scratch clone, or
  `mv kit/private /tmp/... && mkdir kit/private`) and run `uv run pytest -q` → PASS; restore.
- [ ] **Step 6:** Commit.

### Task 10: Doctor and CLI

**Files:** Rewrite `fg/eval/doctor.py`; modify `fg/cli.py`; rewrite `tests/test_eval_cli.py`; modify
`tests/test_private_kit.py`.

**Interfaces:**
- Consumes: `Podman`, `PodmanUnavailable`, `missing_images`, `build_argv` (Tasks 3–4); `run_pipeline`,
  `RunContext` (Task 9); `ADAPTERS`, `Harness` (Task 6).
- Produces: `doctor(cfg, containers_factory, deep=False, cleanup=False, confirm=input, env_file=ROOT/".env",
  runner=subprocess.run) -> list[Check]`; `Check` and `format_checks` unchanged.
- Checks, in order: `.env` (`OPENROUTER_API_KEY` present; never printed), `podman` (`podman info`), `images`
  (one check per image: built, or the build command as the fix), `private kit`, `harness:<combo>` (harness id in
  `ADAPTERS`), `provider:<model>@<provider>` (unchanged), `key` (start the `doctor` run's proxies, `curl
  http://keyproxy/api/v1/key` from an agent container → 200; 401 → "OpenRouter rejected the key").
  `--deep`: one round per combo and per role (`DEEP_PROMPT` unchanged) through `Harness.round`, each in its own
  session under `runs/.doctor/<timestamp>/`, passes when `final_text` is non-empty and `status == "ok"`; reports
  the cost. `--cleanup`: lists `fg-` containers and networks (`list_fg`) and removes them on `y`.
- CLI: `fg images build [--only NAME]` builds missing images (agent, keyproxy, egress, scorer); `fg agents`
  removed; `fg run` refuses (exit 2) when `.env` lacks the key, any image is missing, or the combo's harness is
  unknown; `PodmanUnavailable`/`ScorerUnavailable` → exit 1 with "The run is saved and resumable"; `fg run-step`
  takes the new step names; `--from-step` refusals as today with the new names (re-running `design` warns that
  it resets `work/main`).

- [ ] **Step 1: Failing tests:** `test_doctor_reports_each_check`, `test_doctor_missing_key`,
  `test_doctor_never_prints_key`, `test_doctor_image_missing_offers_build_command`,
  `test_doctor_key_rejected`, `test_doctor_deep_one_round_per_combo_and_role` (FakeContainers),
  `test_doctor_deep_error_is_a_failed_check_and_continues`, `test_doctor_checks_each_provider_pin`,
  `test_cleanup_requires_confirmation`, `test_images_build_builds_only_missing`,
  `test_run_refuses_without_images`, `test_run_refuses_without_key`, `test_run_resumes_unfinished_first`,
  `test_run_podman_unavailable_exits_1_resumable`, `test_run_step_refusals_with_new_step_names`;
  `test_private_kit.py`: `agents` → `images` in the no-private-kit set.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** `uv run pytest -q` → PASS. **Step 5:** Commit.

### Task 11: Task prompts — drafts for the user's OK

**Files:** `kit/task/design-prompt.md`, `kit/task/build-prompt.md` (created in Task 9 as working drafts).

Split `agent-prompt.md`: **design** = read brief and contract; analyse; ask clarifying questions as plain text
(several rounds allowed, at most 5); when there are no more questions, write `docs/design.md` (data model, time
zones, recurrence, overlaps, code organisation, decisions and trade-offs, and every answer received); reply
briefly once written. **build** = read brief, contract and `docs/design.md`; implement in Python 3.12 + FastAPI
exactly to the contract in the workspace root (`run.sh`, `requirements.txt`, code, own tests); run the tests;
do not ask questions (decide and record in `docs/design.md`); finish with the short report. Both keep the
closing line about quality mattering and carry the kit's agent instruction ("You are a software engineer
working in this workspace. Follow the user's instructions exactly. Ask any questions as plain text in your
reply.") at the top, since there is no agent config any more.

- [ ] **Step 1:** Show both drafts to the user and get an explicit OK on the wording. **No live run (Task 12's
  smoke test excepted, which uses its own tiny prompt) before this OK.**
- [ ] **Step 2:** Apply edits; commit.

### Task 12: Live checks and open items

Needs `.env`. Costs cents.

**Files:** Create `tests/test_harness_live.py` (marked `live`, skipped unless `FG_LIVE=1`); register the marker
in `pyproject.toml`; create `docs/direct-harnesses-decisions.md` (if not yet created).

- [ ] **Step 1:** Live smoke test: per harness, one two-round session through `Harness` with real images and
  proxies (round 2 must recall round 1). `FG_LIVE=1 uv run pytest -m live -q` → 3 passed.
- [ ] **Step 2:** `uv run python -m fg doctor --deep` → every check `[ok]`. Paste the (key-free) output into the
  decisions doc.
- [ ] **Step 3: Open items** — settle and record each with evidence:
  1. Serving provider: check OpenRouter's response headers / body `provider` field on the Pi and Codex rounds
     (and `/api/v1/generation?id=` with the ids from those responses); if it can be confirmed, record it per
     session in `meta.yaml` (`served_by`), else record that only the requested pin is recorded.
  2. Proxy route for all three (from Tasks 4–5).
  3. Reasoning effort reaching GPT through Codex: compare reasoning token counts at `low` vs `medium` on one
     prompt, or check the request body via a temporary nginx log of the request line only (no headers).
  4. Resume through `podman exec` in a long-running container (from Task 5 and the smoke test).
  5. Exact versions and digests (from Task 3).
  Also: Codex `--sandbox read-only` inside the container (Landlock may be unavailable; if so, the simulated user
  runs with `danger-full-access` on its empty folder and the ruling says so); `--userns keep-id` file ownership
  on the macOS machine; the `Agent` tool name in Claude Code 2.1.347.
- [ ] **Step 4:** Commit.

### Task 13: Docs and reference sweep

**Files:** Modify `README.md`, `docs/runbook.md`, the three `reports/*.md` (one label line each); update
`docs/direct-harnesses-decisions.md`.

- [ ] **Step 1:** README: harness ids, `fg images build`, `fg doctor`, `fg run`; layout (`fg/harness`,
  `fg/eval`, `kit/eval`, `kit/containers`). Runbook "Stage 2" rewritten: setup (`.env` with
  `OPENROUTER_API_KEY`, Podman / `podman machine`, `fg images build`), running, resuming (kill-safe), re-running
  steps, cleanup, what each session sees; stage 1 manual steps refer to the design and build prompts.
- [ ] **Step 2:** Reports: add under each title "Run on the earlier transport (Omnigent) with a single build
  session; not comparable with runs under the direct-harness design." — this is the migration label the spec
  asks for, so `reports/` is excluded from the sweep below.
- [ ] **Step 3:** `git grep -n -i -e omnigent -e agent-poc -- fg tests kit README.md docs/runbook.md` → no
  output. (Specs, plans and `docs/stage2-decisions.md` are dated records and keep their wording.)
- [ ] **Step 4:** Final verification: `uv run pytest -q` with and without `kit/private` → all pass; `fg doctor
  --deep` → all ok. Commit.
