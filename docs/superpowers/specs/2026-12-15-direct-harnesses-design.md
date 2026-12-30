# Frontier Gap: running the harnesses directly (no Omnigent) — design

Date: 2026-12-15 · Status: approved by the user (2026-12-15) · Replaces the transport and run flow in
`2026-12-14-frontier-gap-stage2-design.md` (stage 2). The stage 1 task, hidden tests and scoring are unchanged,
except that the task prompt is split in two (see Run flow).

## Intent

Make the public repo self-contained. Today a run goes through an Omnigent server, NVIDIA OpenShell sandboxes and
a sandbox image, all of which live in a separate private project (agent-poc). Outside readers cannot reproduce a
run, and most kit bugs so far came from that layer: the 100-item window, flat `/items` entries, the
question-tool hang, stopped sandboxes and runner binding.

After this change a run needs only Podman, the images built from this repo, and an OpenRouter key.

## Goals

- One agent image, built from this repo, with Claude Code, Pi and the Codex CLI at pinned versions.
- The kit drives each harness through its own headless JSON mode, in one container per session.
- A run is a fixed sequence of builder sessions: **design, build, then one session per change request**.
- Codex becomes usable; the simulated user and the reviewer move to it.
- Provider keys never reach the agent's container.

## Non-goals

- Keeping Omnigent as an alternative backend. It is removed, not abstracted.
- Making new results comparable with the Omnigent-era runs. Baselines are re-run (see Migration).
- OpenCode. It can be added later as one more adapter.
- Plan-driven runs (see Future variant).

## Anti-goals

- A harness wrapper that changes what the agent can do beyond the rules below (as Omnigent's `sys_os_*` tools
  did). Each harness runs as it ships.
- Any key, token or account detail in a run directory, a transcript, or the agent's environment.

## Approaches considered

1. **Bundle a minimal Omnigent + OpenShell stack in this repo.** Keeps the current code, but adds a server, a
   gateway, auth setup and a custom sandbox image to maintain. Rejected: the most components, and the Omnigent
   layer is where the bugs were.
2. **"Bring your own Omnigent".** The least work, but not self-contained.
3. **Run the harnesses directly in Podman (chosen by the user).** The fewest dependencies; the stage 2 driving
   layer is rewritten.

## Terms

- **Session:** one conversation between the kit and one agent, from its first message to its end. Each session
  runs in its own container, started for it and removed when it ends.
- **Round:** within a session, the kit sends a message and the agent works until it replies. The design
  session can have several rounds (questions and answers); the others usually have one.

## Run flow

Every builder session uses the combination under test (its harness and model) and starts fresh. It has no
memory of earlier sessions, only what is on disk.

| # | Session | Starts with | Ends when |
|---|---|---|---|
| 1 | **Design** | `brief.md`, `contract.md`, the design prompt | `docs/design.md` exists and the agent's reply asks no questions |
| 2 | **Build** | the same folder: brief, contract, `docs/design.md`; the build prompt | the agent replies without questions and `run.sh` exists |
| 3 … 2+N | **Change request** (one per CR, N = 5 today) | an export of the previous commit, the maintainer prompt with the CR | the agent replies without questions |

Then the reviewer (Codex) scores the result, as today.

**Design session.** The agent analyses the requirements and asks clarifying questions, in as many rounds as it
needs, up to **5 rounds**. The simulated user answers each round: questions matching A1–A5 get the answer
sheet's text verbatim, any other question gets "Your call — decide, and note the decision in docs/design.md."
After the 5th round, or when the agent stops asking, the agent writes `docs/design.md` in the same session. If it
replies without questions and without the design doc, it is told to write it (a nudge).

**Build session.** The agent sees only the brief, the contract and the design doc, not the questions and answers.
An answer that never made it into the design doc is lost, so the build measures the design doc as a hand-over
document. It writes the code and its own tests and runs them.

**Change-request sessions.** Unchanged from today: one fresh session per CR, applied in order, each committed and
footprinted.

**Questions outside the design session** get "Do not ask questions; decide and note it in docs/design.md." and
count as late questions, as today.

**When a session ends.** A reply ends the session unless it contains questions (answered, and the session
continues) or a required file is missing (nudge). The kit no longer asks the simulated user whether the agent is
"finished". That judgement caused the false nudges seen in the Omnigent runs: complete reports were classified
as unfinished in 5 of 6 extra change-request rounds. Nudges stay capped at 3 per session; after that the outcome
is `stalled`.

**Prompts.** `kit/task/agent-prompt.md` is split into `design-prompt.md` (analyse, ask, then write the design)
and `build-prompt.md` (build from the design; write and run tests; report). The design rubric and the
maintainer prompt are unchanged. The kit's agent instruction carries over: be a software engineer following
the user's instructions, and ask questions as plain text.

## Spike findings (2026-12-15, throwaway image, all three over OpenRouter)

| | Claude Code 2.1.347 | Pi 0.73.1 | Codex CLI 0.177.4 |
|---|---|---|---|
| Headless round | `claude -p … --output-format stream-json --verbose` | `pi -p --mode json …` | `codex exec --json …` |
| Next round | `--resume <session_id>` | `--session <id> --session-dir <dir>` | `codex exec resume <thread_id> …` |
| Remembered round 1 | yes | yes | yes |
| Model route | `ANTHROPIC_BASE_URL=https://openrouter.ai/api`, model `anthropic/claude-opus-5.5` | `--provider openrouter`, pins from `models.json` | `config.toml` provider `openrouter`, `wire_api = "responses"` |
| Cost reported | `result.total_cost_usd`: a **running total for the session** | per assistant message: `usage.cost.total` (this round only) | `turn.completed.usage` tokens only, a **running total for the session**; priced with `prices.yaml` |
| Round end | the process exits; last line `type: result` | the process exits; `agent_end` | the process exits; `turn.completed` |

Also seen:
- In `-p` mode Claude Code has no AskUserQuestion, so the question-tool hang cannot happen.
- Claude Code's default tools include WebSearch, WebFetch and Task (subagents).
- Codex waits on stdin unless it is closed.
- OpenRouter's generation lookup returned "not found" for Pi's response ids, so the serving provider could not
  be confirmed this way (see Open items).

## Design

### Images

- `kit/containers/agent/Containerfile` contains:
  - Python 3.12, which the built app needs;
  - Node 22, `git` and `ripgrep`;
  - `@anthropic-ai/claude-code`, `@mariozechner/pi-coding-agent` and `@openai/codex` at exact versions.

  Base images are pinned by digest. It runs as a non-root user, with `/work` as the work folder. No keys or
  config are baked in.
- `kit/containers/keyproxy/`: a small reverse proxy (nginx) that forwards to `https://openrouter.ai` and adds
  `Authorization: Bearer <OpenRouter key>`. The key reaches only this container. It comes from `.env` and is never
  written to a run directory.
- `kit/containers/egress/`: an allowlist proxy (tinyproxy) for the Python package index only (pypi.org,
  files.pythonhosted.org).
- The scorer image is unchanged.

### Network and keys

Both proxies start once per run, on that run's internal Podman network.

- The agent container gets a dummy key and points every harness at the key proxy:
  - Claude Code: `ANTHROPIC_BASE_URL=http://keyproxy/api`;
  - Pi: the `baseUrl` in `models.json`;
  - Codex: `base_url` in `config.toml`.

  A leaked dummy key is worthless. The agent can still spend through the proxy, which the run budget already
  bounds.
- Builder sessions may install packages through the egress proxy. They have no other internet access: no web
  search and no fetching answers.
- The judges reach only the key proxy.

### Sessions in containers

A session has:
- a kit-written home folder (`run_dir/sessions/<name>/home`), holding the harness's config and session files;
- a work folder mounted at `/work`.

The kit starts the session's container once (`podman run -d`, idle) and runs each round inside it
(`podman exec`), resuming the harness's own session. It removes the container when the session ends.

```
class Harness(Protocol):
    def round(self, s: Session, message: str, budget: RoundBudget) -> RoundResult: ...

RoundResult: items (normalised: message / function_call / function_call_output / error),
             final_text, session_cost_usd, status: ok | error | timeout | over_budget,
             harness_session_id
```

- **Adapters:** three (`claude_code`, `pi`, `codex`). Each builds the command line and parses that harness's JSON
  lines into the kit's normalised items, so `transcript.json` keeps today's shape.
- **Live budget checks:** the kit reads the output as it streams. It stops the session when the session passes
  its time limit, or when its running cost passes its cost budget:
  - Claude: the running total in the stream;
  - Pi: the sum of its per-message costs;
  - Codex: its token counts, priced.

  So a session cannot run on past its budget between checks.
- **Resume after a kit crash:** the harness's session files are on disk, so the kit starts a new container on
  the same folders and re-sends the interrupted round.

### Roles

| Role | Harness + model | Sessions per run |
|---|---|---|
| Builder (design, build, each CR) | the combination under test | 2 + N |
| Simulated user | Codex + `openai/gpt-6.2-sol`, reasoning effort medium (user decision, 2026-12-15) | one per builder session (it only classifies) |
| Reviewer | Codex + `openai/gpt-6.2-sol`, medium (user decision, 2026-12-15) | 1 |

- **Simulated user:** runs in an empty work folder with Codex's read-only sandbox. Each classification is one
  round, using the same prompt and parser as today, minus the "finished" field. It detects questions and
  matches them to A1–A5; the kit replies from the answer sheet.
- **Reviewer:** works on an export with the identifying files removed, plus the rubrics.

### Workspaces

- **Design and build** share one work folder, seeded with `brief.md` and `contract.md`. After the build the kit
  scrubs it and commits it into `run_dir/workspace` (`agent build`, as today's `fetch`). The design doc is also
  committed after the design session (`agent design`), so the build's own changes to it are visible in the
  footprint.
- **Each CR:** `/work` is an export of the previous commit, with no `.git`. Afterwards the kit copies it back
  and commits.
- **Review:** an export with the identifying files removed, plus the rubrics.

### Tools the agent may use

Each harness keeps its own tools, except two that are off for every combination (user decision, 2026-12-15):

- **Web access:** Claude Code runs with `--disallowedTools WebSearch,WebFetch`; Codex's web search stays off; Pi
  has none.
- **Subagents:** Claude Code's Task tool is also disallowed, so every combination works as one agent, as Pi and
  Codex do.

### Configuration

- `combos.yaml` keeps its shape. Harness ids become `claude-code`, `pi` and `codex`, and provider pins move
  into the kit.
- The kit writes Pi's `models.json` (with `openRouterRouting.only` and fallbacks off) and Codex's `config.toml`
  for each session.
- Claude models keep routing through the OpenRouter account's Anthropic key.
- `.env` holds only `OPENROUTER_API_KEY`, plus the optional Podman connection.

### What changes in the code

- **Removed:** `fg/omnigent/client.py`, `tests/fake_omnigent.py`, agent install and sync,
  `kit/omnigent/agents`, the Omnigent checks in `fg doctor`, and all agent-poc references.
- **New:**
  - `fg/harness/`: session, container runner, the three adapters, proxy and network setup;
  - the agent, key-proxy and egress images;
  - `design-prompt.md` and `build-prompt.md`.
- **Steps:** `design`, `build`, `score-build`, `CR1` … `CRn`, `review`, `score`. The separate `fetch` step
  goes, because the work folder is on disk.
- **Kept:**
  - the turn-loop rules (answers verbatim, at most 3 nudges per session, outcomes);
  - the simulated user's classification and replies;
  - `pipeline`, `redact` and `scorer`;
  - scoring, footprint and report.
- **`fg doctor`:** checks Podman, the images, the OpenRouter key (through the proxy) and the provider endpoints
  (an unchanged check). `--deep` runs one tiny round per combination and role.

### Testing

- Adapter tests on recorded JSON lines from the spike, scrubbed, one file per harness.
- A fake harness: a script in the test fixtures that replays scripted JSON lines. Pipeline tests then run
  without Podman or a network, as the fake Omnigent server does now.
- A live smoke test, marked and skipped by default: one two-round session per harness.

## Migration

- The Omnigent-era results (claude-opus 7–9, pi-deepseek 7–9) stay in `reports/`, labelled as the Omnigent
  transport and the older single-session build. (Removed from `reports/` on 2026-12-30;
  they remain in the git history.)
- New baselines are run under this design: about $14 of Anthropic credit for 3 claude-opus runs, and under $2
  for pi-deepseek and the judges.
- The private kit is unchanged.

## Future variant: plan-driven runs (not in this design)

Design, then an implementation plan, then one session per plan task (tracking progress in the plan), then the
change requests. Running the same combinations both ways would show how much a structured workflow narrows
the gap. It stays out of the baseline for three reasons:

- it changes what is measured;
- the service is small;
- the number of sessions would depend on how finely each model splits its plan.

## Calls made after the builder check (mine; the user may override)

- **Virtualenvs:** the agent may create one anywhere in `/work`. The existing fetch exclusions (`.venv`,
  `.fg-venv`, caches) still apply.
- **Budgets** are per session and cumulative. For Codex the running cost is priced from its token counts with
  `prices.yaml`: cached input at the cache-read price, the rest at the input price. It is recorded as an
  estimate, and it is good enough as the stop trigger. The design session gets its own budget in `combos.yaml`.
- **Session statuses → outcomes:** `timeout` and `over_budget` end the session with outcome `budget`; `error`
  ends it `crashed`. In all three cases the work folder is still committed and scored, as today.
- **`state.json`** records, per session, the harness session id, home folder, rounds, questions and nudges. A
  round cut off by a kit crash is re-sent, and its cost counts again; the running total shows what was spent.
- **`tool_calls`** counts the harness's tool-use events: Claude `tool_use`, Pi `toolCall`, Codex
  `command_execution` and file changes.
- **Provider pins** are applied where the harness can send them (Pi's `models.json`). Claude keeps routing
  through the OpenRouter account's Anthropic key, and GPT is served only by OpenAI. `fg doctor` keeps checking
  that each pinned provider is listed. If the pin cannot be confirmed per request (see Open items), the kit
  records the requested pin.
- **Podman:** supported on Linux, and with `podman machine` on macOS (the current setup), locally or via
  `FG_PODMAN_CONNECTION`.
- **Artifacts:** the agent hash in `meta.yaml` covers the image digest and the generated harness config.
  `card.json` and `fg report` are unchanged.

## Open items to settle during the build

- Confirm the serving provider. Pi's pin is the same `models.json` as today, but OpenRouter's generation lookup
  returned "not found" for its ids; check OpenRouter's activity data or response headers instead.
- Confirm the proxy route for all three; only the direct route was tested.
- Confirm that reasoning effort reaches GPT through Codex (`model_reasoning_effort`).
- Confirm that each harness's resume works through `podman exec` in a long-running container; the spike used
  one container per round.
- Pin exact versions and digests in the Containerfile.

## Left to the builder

File layout inside `fg/harness/`, the proxies' config details, how streamed lines are buffered, the fake
harness's script format, and the exact wording of the two new task prompts (reviewed with the user before the
baseline runs).
