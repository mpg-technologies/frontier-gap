"""Command line: python -m fg <command> ..."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import fg


def _write(data, out: str | None) -> None:
    text = json.dumps(data, indent=2)
    if out:
        Path(out).write_text(text)
    print(text)


def _make_client():
    from fg.omnigent.client import OmnigentClient
    return OmnigentClient.from_env()


# Commands that need the private kit (hidden tests, answers, change requests, reference).
PRIVATE_CMDS = frozenset({"test", "footprint", "validate", "run", "run-step"})


def _err(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def _done_from(state: dict | None, step: str) -> list[str]:
    from fg.omnigent.pipeline import STEPS
    steps = (state or {}).get("steps") or {}
    return [s for s in STEPS[STEPS.index(step):] if (steps.get(s) or {}).get("status") == "done"]


def _refusal(run_dir: Path, state: dict | None, step: str) -> str | None:
    done = _done_from(state, step)
    if not done:
        return None
    return (f"{run_dir}: step {step} or a later step is already done ({', '.join(done)}). Re-running would refetch "
            "from a builder session that was already deleted (empty workspace) or reset the workspace to the "
            "agent-build tag. Pass --force to do it anyway.")


def _podman_connection() -> str | None:
    from fg import ROOT
    from fg.omnigent.client import read_env
    return read_env(ROOT / ".env").get("FG_PODMAN_CONNECTION") or None


def _score_fn():
    import functools
    from fg.omnigent.scorer import run_fg
    return functools.partial(run_fg, connection=_podman_connection())


def _image_missing() -> str | None:
    """Why the scorer image cannot be used, with the build command; None if it is there."""
    import shlex
    from fg.omnigent import scorer
    connection = _podman_connection()
    build = shlex.join(scorer.build_argv(connection))
    try:
        if scorer.image_exists(connection):
            return None
        problem = f"scorer image {scorer.scorer_image()} is not built"
    except OSError as e:
        problem = f"podman not runnable ({e}); scorer image {scorer.scorer_image()} unchecked"
    return f"{problem}. Build it first (or run `fg doctor`): {build}"


def _cmd_doctor(a) -> int:
    import subprocess
    from fg.omnigent import doctor as dr
    from fg.omnigent.config import ConfigError, load_config
    try:
        cfg = load_config()
    except ConfigError as e:
        return _err(f"config error: {e}")
    checks = dr.doctor(_make_client, cfg, deep=a.deep, cleanup=a.cleanup, env_file=dr.ROOT / ".env",
                       runner=subprocess.run)
    print(dr.format_checks(checks))
    return 0 if all(c.ok for c in checks) else 1


def _cmd_agents_sync(a) -> int:
    from fg.omnigent import pipeline
    from fg.omnigent.client import OmnigentError, OmnigentUnavailable
    from fg.omnigent.config import ConfigError, load_config
    try:
        ids = pipeline.ensure_agents(_make_client(), load_config())
    except (ConfigError, ValueError, OmnigentError, OmnigentUnavailable) as e:
        return _err(f"agents sync failed: {e}")
    for name, aid in sorted(ids.items()):
        print(f"{name}  {aid}")
    return 0


def _cmd_run(a) -> int:
    from fg.omnigent import pipeline
    from fg.omnigent.client import OmnigentError, OmnigentUnavailable
    from fg.omnigent.config import ConfigError, load_config
    from fg.omnigent.doctor import harness_available, harness_fix
    from fg.omnigent.scorer import ScorerUnavailable
    try:
        cfg = load_config()
    except ConfigError as e:
        return _err(f"config error: {e}")
    if a.combo not in cfg.combos:
        return _err(f"unknown combo {a.combo!r}; expected one of {', '.join(cfg.combos)}")
    role = cfg.combos[a.combo]
    if not harness_available(role):
        return _err(f"combo {a.combo} is unavailable: harness {role.harness} is not in the sandbox image; "
                    f"fix: {harness_fix(role.harness)}")
    if a.from_step and a.from_step not in pipeline.STEPS:
        return _err(f"unknown step {a.from_step!r}; expected one of {', '.join(pipeline.STEPS)}")
    combo_dir = pipeline.RUNS / a.combo
    resume = pipeline.unfinished_runs(combo_dir)
    if a.from_step and not a.force:
        for d in resume:
            msg = _refusal(d, pipeline.load_state(d), a.from_step)
            if msg:
                return _err(msg)
    missing = _image_missing()  # before any run starts or resumes: a paid build must not fail on scoring
    if missing:
        return _err(missing)
    try:
        client = _make_client()
    except ValueError as e:
        return _err(str(e))
    numbers = [int(d.name) for d in resume] + pipeline.next_run_numbers(combo_dir, a.runs)
    score_fn = _score_fn()
    try:
        for n in numbers:
            ctx = pipeline.RunContext(combo_dir / str(n), a.combo, n, cfg, client, score_fn=score_fn)
            print(f"run {a.combo}/{n}")
            state = pipeline.run_pipeline(ctx, from_step=a.from_step if n in {int(d.name) for d in resume} else None)
            print(f"run {a.combo}/{n}: done={state.get('done')} not_scored={state.get('not_scored')}")
    except OmnigentUnavailable as e:
        print(f"Omnigent unreachable ({e}). The run is saved and resumable: re-run the same command.",
              file=sys.stderr)
        return 1
    except OmnigentError as e:
        print(f"Omnigent error: {e}. The run is saved and resumable: re-run the same command.", file=sys.stderr)
        return 1
    except ScorerUnavailable as e:
        print(f"Scorer unavailable ({e}). The run is saved and resumable: fix Podman (`fg doctor`), then re-run "
              "the same command.", file=sys.stderr)
        return 1
    return 0


def _cmd_run_step(a) -> int:
    from fg.omnigent import pipeline
    from fg.omnigent.client import OmnigentError, OmnigentUnavailable
    from fg.omnigent.config import ConfigError, load_config
    from fg.omnigent.scorer import ScorerUnavailable
    run_dir = Path(a.run_dir).resolve()
    if a.step not in pipeline.STEPS:
        return _err(f"unknown step {a.step!r}; expected one of {', '.join(pipeline.STEPS)}")
    if not run_dir.name.isdigit():
        return _err(f"{run_dir} is not a run directory (expected runs/<combo>/<n>)")
    state = pipeline.load_state(run_dir)
    msg = None if a.force else _refusal(run_dir, state, a.step)
    if msg:
        return _err(msg)
    try:
        cfg = load_config()
    except ConfigError as e:
        return _err(f"config error: {e}")
    combo = (state or {}).get("combo") or run_dir.parent.name
    if combo not in cfg.combos:
        return _err(f"unknown combo {combo!r}")
    try:
        ctx = pipeline.RunContext(run_dir, combo, int(run_dir.name), cfg, _make_client(), score_fn=_score_fn())
        pipeline.run_step(ctx, a.step)
    except (OmnigentUnavailable, OmnigentError) as e:
        print(f"Omnigent problem ({e}). State is saved; re-run the step.", file=sys.stderr)
        return 1
    except ScorerUnavailable as e:
        print(f"Scorer unavailable ({e}). State is saved; fix Podman, then re-run the step.", file=sys.stderr)
        return 1
    except ValueError as e:
        return _err(str(e))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fg")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("test", help="run the hidden tests against an app directory")
    t.add_argument("app_dir")
    t.add_argument("--crs", default="", help="active change requests, e.g. CR1,CR2")
    t.add_argument("--tests", default=None, help="hidden tests directory (default kit/private/hidden_tests)")
    t.add_argument("--out")
    q = sub.add_parser("quality", help="static quality metrics of an app directory")
    q.add_argument("app_dir")
    q.add_argument("--out")
    m = sub.add_parser("mutation", help="mutation score of the workspace's own tests")
    m.add_argument("app_dir")
    m.add_argument("--out")
    f = sub.add_parser("footprint", help="what a change request touched, and base regressions after it")
    f.add_argument("repo")
    f.add_argument("rev_from")
    f.add_argument("rev_to")
    f.add_argument("--crs", default="")
    f.add_argument("--out")
    sc = sub.add_parser("score", help="scorecard for one run directory")
    sc.add_argument("run_dir")
    sc.add_argument("--out")
    rp = sub.add_parser("report", help="Frontier Gap report from scorecard JSON files")
    rp.add_argument("scorecards", nargs="+")
    rp.add_argument("--baseline", required=True)
    rp.add_argument("--out")
    v = sub.add_parser("validate", help="prove the hidden tests catch every mutant of the reference")
    v.add_argument("--out")
    dc = sub.add_parser("doctor", help="preflight: .env, token, server, harnesses, Podman, scorer image")
    dc.add_argument("--deep", action="store_true", help="also run a one-message session per combo and role (costs cents)")
    dc.add_argument("--cleanup", action="store_true", help="list and, on confirmation, delete stale fg: sessions")
    ag = sub.add_parser("agents", help="manage the kit's Omnigent agents")
    ag.add_argument("action", choices=["sync"])
    rn = sub.add_parser("run", help="run a combination through Omnigent end to end")
    rn.add_argument("--combo", required=True)
    rn.add_argument("--runs", type=int, default=3)
    rn.add_argument("--from-step")
    rn.add_argument("--force", action="store_true", help="allow --from-step over steps that are already done")
    rs = sub.add_parser("run-step", help="re-run one step of a run directory")
    rs.add_argument("run_dir")
    rs.add_argument("step")
    rs.add_argument("--force", action="store_true", help="allow re-running a step that is already done")
    a = p.parse_args(argv)

    if a.cmd in PRIVATE_CMDS and not (a.cmd == "test" and a.tests) and not fg.has_private():
        return _err(fg.PRIVATE_MISSING)

    if a.cmd == "test":
        from fg.runner import HIDDEN_TESTS, run_hidden_tests
        crs = [c for c in a.crs.split(",") if c]
        r = run_hidden_tests(Path(a.app_dir), crs, Path(a.tests) if a.tests else HIDDEN_TESTS)
        _write(r, a.out)
        return 0 if r["ok"] else 1
    if a.cmd == "quality":
        from fg.quality import quality
        _write(quality(Path(a.app_dir)), a.out)
        return 0
    if a.cmd == "mutation":
        from fg.mutation import mutation
        _write(mutation(Path(a.app_dir)), a.out)
        return 0
    if a.cmd == "footprint":
        from fg.footprint import footprint
        _write(footprint(Path(a.repo), a.rev_from, a.rev_to, [c for c in a.crs.split(",") if c]), a.out)
        return 0
    if a.cmd == "score":
        from fg.score import score
        _write(score(Path(a.run_dir)), a.out)
        return 0
    if a.cmd == "report":
        from fg.report import report
        md = report([json.loads(Path(p).read_text()) for p in a.scorecards], a.baseline)
        if a.out:
            Path(a.out).write_text(md)
        print(md)
        return 0
    if a.cmd == "validate":
        from fg.validate import format_report, validate
        r = validate()
        if a.out:
            Path(a.out).write_text(json.dumps(r, indent=2))
        print(format_report(r))
        return 0 if r["ok"] else 1
    if a.cmd == "doctor":
        return _cmd_doctor(a)
    if a.cmd == "agents":
        return _cmd_agents_sync(a)
    if a.cmd == "run":
        return _cmd_run(a)
    if a.cmd == "run-step":
        return _cmd_run_step(a)
    return 2
