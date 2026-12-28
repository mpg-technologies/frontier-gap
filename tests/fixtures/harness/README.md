# Recorded harness sessions

One two-round session per harness. Those of Claude Code and Codex are live, recorded on 2026-12-15 by `scripts/record_harness_fixtures.py`
(`uv run python -m scripts.record_harness_fixtures`) through the kit's Podman layer and key proxy, on the
`harness` podman machine (applehv, linux/arm64).

| File | Harness | Model |
|---|---|---|
| `claude_code.jsonl` | Claude Code 2.1.347 | `anthropic/claude-opus-5.5` |
| `pi.jsonl` | Pi (`@earendil-works/pi-coding-agent`) 1.12.0 | none: scripted replies under the name `deepseek/deepseek-v4.1-flash-1017` |
| `codex.jsonl` | Codex CLI 0.177.4 | `openai/gpt-6.2-sol`, `model_reasoning_effort = "medium"` |

The session of Pi is not live. The real Pi ran in the agent image on 2026-12-28 without a network, against the stand-in provider
`fake_provider.mjs`, so its replies, token counts and costs are made up. Its events are real.

Each harness ran in one long-running agent container (`podman run -d`, idle, uid 1000, home folder at
`/home/agent`, work folder at `/work`). Round 1 ("Create hello.txt containing the word kiwi, then reply DONE.") and
round 2 ("What word did you write? Reply with the word only.", resuming the harness's session) were each one
`podman exec` with stdin closed. Both rounds exited 0, `hello.txt` held `kiwi`, and round 2 answered `kiwi`.

## Format

Each round's stdout lines follow a marker line that is not harness output:

```
{"fg_fixture": {"round": 1, "argv": ["claude", "-p", ...]}}
```

`argv` is the exact command run inside the container (after `podman exec <name>`).

## Scrubbing

Each line was parsed and passed through `fg.eval.redact.scrub_obj`, then re-serialised compactly. Host paths (home,
repo, temp folder) became `/HOST` and the host user name `HOSTUSER` (none occurred). Per-call ids were replaced by
stable numbered placeholders, keeping links between lines: OpenRouter generation ids (`gen-fixture0001`), Anthropic
message ids (`msg_fixture0001`) and tool-use ids (`toolu_fixture0001`). Session and thread ids (UUIDs, needed for
resume), item ids, timestamps and costs are as recorded. The agent container held only dummy keys.
