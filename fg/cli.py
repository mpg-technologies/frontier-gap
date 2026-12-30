"""Command line: python -m fg <command> ..."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import fg
from fg import sandbox
from fg.run_artifacts import SCORECARD, saved_artifact


def _write(data, out: str | None) -> None:
    text = json.dumps(data, indent=2)
    if out:
        Path(out).write_text(text)
    print(text)


def _env_file() -> Path:
    return fg.ROOT / ".env"


def _containers(cfg, combo):
    from fg.harness.containers import Podman
    return Podman(_podman_connection(), _env_file(), backends=cfg.backends_for(combo))


# Commands that need the private kit (hidden tests, answers, change requests, reference).
PRIVATE_CMDS = frozenset({"calibrate", "evidence", "test", "footprint", "validate", "run", "run-step", "pilot"})


def _err(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def _print_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


_DESIGN_WARNING = "note: re-running design resets work/main (the design session starts again on a fresh workspace)."


def _done_from(state: dict | None, step: str) -> list[str]:
    from fg.eval.pipeline import STEPS
    steps = (state or {}).get("steps") or {}
    return [s for s in STEPS[STEPS.index(step):] if (steps.get(s) or {}).get("status") == "done"]


STOP_BATCH = 3  # exit code: something that would spoil or waste further paid runs


def _refusal(run_dir: Path, state: dict | None, step: str) -> str | None:
    done = _done_from(state, step)
    if not done:
        return None
    return (f"{run_dir}: step {step} or a later step is already done ({', '.join(done)}). Re-running discards "
            "its sessions, work folders and commits (the workspace goes back to the step before). Pass --force to "
            "do it anyway.")


def _podman_connection() -> str | None:
    from fg.eval.config import read_env
    return read_env(_env_file()).get("FG_PODMAN_CONNECTION") or None


def _score_fn():
    import functools
    from fg.eval.scorer import run_fg
    return functools.partial(run_fg, connection=_podman_connection())


def _evidence_fn():
    import functools
    from fg.evidence import collect
    return functools.partial(collect, connection=_podman_connection())


def _score_summary(run_dir: Path) -> str:
    path = saved_artifact(run_dir, SCORECARD)
    if not path.is_file():
        return ""
    card = json.loads(path.read_text())
    return f" score={card['total'] if card['total'] is not None else card['status']}"


def _legacy_score_profile(version: str) -> str:
    return {"v1": "legacy", "v2": "measured", "v2-expanded": "expanded",
            "v2-historical": "historical"}.get(version, version)


def _preflight() -> str | None:
    """Why a run cannot start (no key in .env, or images not built), with the fix; None when it can."""
    import subprocess
    from fg.eval.config import read_env
    from fg.harness import images
    if not read_env(_env_file()).get("OPENROUTER_API_KEY"):
        return f"{_env_file()} has no OPENROUTER_API_KEY. Add it (see `fg doctor`)."
    try:
        missing = images.missing_images(_podman_connection(), subprocess.run)
    except OSError as e:
        return f"podman not runnable ({e}); images unchecked. Fix Podman (`fg doctor`)."
    if missing:
        return f"images not built: {', '.join(missing)}. Build them first: python -m fg images build"
    return None


def _cmd_images_build(a) -> int:
    import shlex
    import subprocess
    from fg.eval import scorer
    from fg.harness import images
    connection = _podman_connection()
    try:
        todo = [a.only] if a.only else images.missing_images(connection, subprocess.run)
        if not todo:
            print("all images are built")
            return 0
        failed = []
        for name in todo:
            argv = scorer.build_argv(connection) if name == "scorer" else images.build_argv(name, connection)
            print(f"building {name}: {shlex.join(argv)}", flush=True)
            if subprocess.run(argv).returncode != 0:
                print(f"build of {name} failed", file=sys.stderr)
                failed.append(name)
    except OSError as e:
        print(f"podman not runnable ({e}). Fix Podman (`fg doctor`).", file=sys.stderr)
        return 1
    return 1 if failed else 0


def _cmd_doctor(a) -> int:
    import subprocess
    from fg.eval import doctor as dr, pipeline
    from fg.eval.config import ConfigError, load_config
    try:
        cfg = load_config()
    except ConfigError as e:
        return _err(f"config error: {e}")
    if a.combo and a.combo not in cfg.combos:
        return _err(f"unknown combo {a.combo!r}; expected one of {', '.join(cfg.combos)}")
    checks = dr.doctor(cfg, lambda: _containers(cfg, a.combo), deep=a.deep, cleanup=a.cleanup,
                       env_file=_env_file(), runner=subprocess.run, runs_dir=pipeline.RUNS, combo=a.combo,
                       runs=a.runs)
    print(dr.format_checks(checks))
    return 0 if all(c.ok for c in checks) else 1


def _cmd_batch(a) -> int:
    from datetime import datetime
    from fg import batches
    from fg.eval import pipeline
    from fg.eval.config import ConfigError, load_config
    from fg.eval.setup import setup
    if a.action == "list":
        for b in batches.load(pipeline.RUNS):
            left = batches.missing(pipeline.RUNS, b)
            status = "unfinished" if any(left.values()) else \
                "needs scoring" if batches.unscored(pipeline.RUNS, b) else "finished"
            print(f"{b['name']}  {status}  " + ", ".join(
                f"{c} {b['runs'] - n}/{b['runs']}" for c, n in left.items()))
        return 0
    if a.action == "left":  # for the batch script: how many runs a combination still needs
        batch = next((b for b in batches.load(pipeline.RUNS) if b["name"] == a.batch), None)
        if batch is None or len(a.combos) != 1 or a.combos[0] not in batch["combos"]:
            return _err("name one combination and its batch")
        print(batches.missing(pipeline.RUNS, batch)[a.combos[0]])
        return 0
    try:
        cfg = load_config()
        known = set(cfg.combos)
        setups = {c: setup(r, cfg.prices) for c, r in cfg.combos.items()}
        combos = a.combos or (a.default_combos.split(",") if a.default_combos and a.resume is None else [])
        batch = batches.open_batch(pipeline.RUNS, known, combos, a.runs, a.resume, a.new, a.yes, datetime.now(),
                                   setups=setups)
    except (ConfigError, batches.BatchError) as e:
        return _err(str(e))
    if batch is None:
        print("nothing was run", file=sys.stderr)
        return 1
    print(batch["name"], batch["runs"], *batch["combos"])  # for the batch script
    return 0


def _cmd_run(a) -> int:
    from fg.batches import BatchError, progress, require_task
    from fg.eval import pipeline
    from fg.eval.config import ConfigError, load_config, read_env
    from fg.eval.doctor import format_checks, free_checks, harness_available, harness_fix
    from fg.eval.scorer import ScorerUnavailable
    from fg.harness.containers import PodmanUnavailable
    from fg.run_artifacts import OtherTask, require_current
    from fg.validity import invalid_reason
    try:
        cfg = load_config()
    except ConfigError as e:
        return _err(f"config error: {e}")
    if a.combo not in cfg.combos:
        return _err(f"unknown combo {a.combo!r}; expected one of {', '.join(cfg.combos)}")
    role = cfg.combos[a.combo]
    if not harness_available(role):
        return _err(f"combo {a.combo} is unavailable: fix: {harness_fix(role.harness)}")
    if a.from_step and a.from_step not in pipeline.STEPS:
        return _err(f"unknown step {a.from_step!r}; expected one of {', '.join(pipeline.STEPS)}")
    combo_dir = pipeline.RUNS / a.combo
    new = a.runs
    if a.batch:
        try:
            require_task(pipeline.RUNS, a.batch)
        except BatchError as e:
            return _err(str(e))
        done, resume = progress(pipeline.RUNS, a.batch, a.combo)
        new = max(0, a.runs - done - len(resume))
    else:
        resume = []
        for d in pipeline.unfinished_runs(combo_dir):
            try:
                require_current(d)
                resume.append(d)
            except OtherTask as e:
                print(f"left as it is: {e}", file=sys.stderr)
    if a.from_step and not a.force:
        for d in resume:
            msg = _refusal(d, pipeline.load_state(d), a.from_step)
            if msg:
                return _err(msg)
    problem = _preflight()  # before any run starts or resumes: a paid build must not die on a missing image
    if problem:
        return _err(problem)
    numbers = [int(d.name) for d in resume] + pipeline.next_run_numbers(combo_dir, new)
    failed = [c for c in free_checks(cfg, a.combo, read_env(_env_file()), len(numbers)) if not c.ok]
    if failed:
        return _err(f"nothing was run:\n{format_checks(failed)}")
    if a.from_step == "design" and resume:
        print(_DESIGN_WARNING, file=sys.stderr)
    containers = _containers(cfg, a.combo)
    score_fn, evidence_fn = _score_fn(), _evidence_fn()
    try:
        for n in numbers:
            ctx = pipeline.RunContext(combo_dir / str(n), a.combo, n, cfg, containers, score_fn=score_fn,
                                      evidence_fn=evidence_fn, progress=_print_progress, batch=a.batch)
            print(f"run {a.combo}/{n}", flush=True)
            state = pipeline.run_pipeline(ctx, from_step=a.from_step if n in {int(d.name) for d in resume} else None)
            print(f"run {a.combo}/{n}: done={state.get('done')} not_scored={state.get('not_scored')}"
                  f"{_score_summary(ctx.run_dir)}")
            invalid = invalid_reason(ctx.run_dir)
            if invalid:
                print(f"STOPPED: run {a.combo}/{n} is invalid: {invalid}", file=sys.stderr)
                return STOP_BATCH
    except pipeline.StepCrashed as e:
        print(f"STOPPED: {e}\nNothing more was run. Fix the cause, then run the same command again: it retries that "
              "step from its start.", file=sys.stderr)
        return STOP_BATCH
    except PodmanUnavailable as e:
        print(f"Podman unavailable ({e}). The run is saved and resumable: fix Podman (`fg doctor`), then re-run "
              "the same command.", file=sys.stderr)
        return 1
    except ValueError as e:  # e.g. .env without OPENROUTER_API_KEY
        return _err(str(e))
    except ScorerUnavailable as e:
        print(f"STOPPED: scorer unavailable ({e}). The run is saved and resumable: fix the cause (`fg doctor` checks "
              "Podman), then run the same command again. It measures again without paying for the step twice.",
              file=sys.stderr)
        return STOP_BATCH
    return 0


def _cmd_run_step(a) -> int:
    from fg.eval import pipeline
    from fg.eval.config import ConfigError, load_config
    from fg.eval.scorer import ScorerUnavailable
    from fg.harness.containers import PodmanUnavailable
    from fg.run_artifacts import OtherTask, require_current, require_scored
    run_dir = Path(a.run_dir).resolve()
    if a.step not in pipeline.STEPS:
        return _err(f"unknown step {a.step!r}; expected one of {', '.join(pipeline.STEPS)}")
    if not run_dir.name.isdigit():
        return _err(f"{run_dir} is not a run directory (expected runs/<combo>/<n>)")
    try:  # measuring again is free and may be done for every version these tests can score
        (require_scored if a.step in ("score-build", "score") else require_current)(run_dir)
    except OtherTask as e:
        return _err(str(e))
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
    problem = _preflight()
    if problem:
        return _err(problem)
    if a.step == "design":
        print(_DESIGN_WARNING, file=sys.stderr)
    try:
        ctx = pipeline.RunContext(run_dir, combo, int(run_dir.name), cfg, _containers(cfg, combo), score_fn=_score_fn(),
                                  evidence_fn=_evidence_fn(), progress=_print_progress)
        pipeline.run_step(ctx, a.step)
    except pipeline.StepCrashed as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        return STOP_BATCH
    except PodmanUnavailable as e:
        print(f"Podman unavailable ({e}). State is saved; fix Podman, then re-run the step.", file=sys.stderr)
        return 1
    except ScorerUnavailable as e:
        print(f"Scorer unavailable ({e}). State is saved; fix the cause, then re-run the step.", file=sys.stderr)
        return 1
    except ValueError as e:
        return _err(str(e))
    return 0


def _cmd_pilot(a) -> int:
    from datetime import datetime
    from fg.changes import HARD
    from fg.eval import config, doctor, pilot, pipeline
    from fg.eval.scorer import ScorerUnavailable
    from fg.harness.containers import PodmanUnavailable
    try:
        cfg = config.load_config()
    except config.ConfigError as e:
        return _err(f"config error: {e}")
    if not HARD:
        return _err("the tests in use have no hard changes to try")
    combos, changes = ([x for x in text.split(",") if x] for text in (a.combos, a.changes or ",".join(sorted(HARD))))
    unknown = sorted(set(combos) - set(cfg.combos)) + sorted(set(changes) - HARD)
    if unknown or not combos or not changes or a.repeats < 1:
        return _err(f"unknown {', '.join(unknown)}" if unknown else "name at least one combination and one repeat")
    problem = _preflight()
    if problem:
        return _err(problem)
    failed = [c for combo in combos for c in doctor.free_checks(cfg, combo, config.read_env(_env_file()), 1) if not c.ok]
    if failed:
        return _err(f"nothing was run:\n{doctor.format_checks(failed)}")
    try:
        folder = pilot.open_pilot(pipeline.RUNS, cfg, combos, a.repeats, changes, a.yes, datetime.now(), new=a.new)
        if folder is None:
            return 2
        pilot.run_pilot(folder, cfg, lambda combo: _containers(cfg, combo), _score_fn(), _print_progress)
    except ValueError as e:  # BatchError, a bad review.yaml
        return _err(str(e))
    except (pipeline.StepCrashed, ScorerUnavailable, PodmanUnavailable) as e:
        print(f"STOPPED: {e}\nNothing more was run. Fix the cause, then run the same command again: it continues this pilot.",
              file=sys.stderr)
        return STOP_BATCH
    print(pilot.report(folder))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fg")
    p.add_argument("--version", action="version", version=f"fg {fg.__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("test", help="run the hidden tests against an app directory")
    t.add_argument("app_dir")
    t.add_argument("--crs", default="", help="active change requests, e.g. CR1,CR2")
    t.add_argument("--tests", default=None, help="hidden tests directory (default kit/private/hidden_tests)")
    t.add_argument("--previous", help="the project before the newest change, for checks that open its database")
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
    profiles = ("measured", "expanded", "historical", "legacy")
    requested = sc.add_mutually_exclusive_group()
    requested.add_argument("--profile", choices=profiles, default="measured", help="scoring profile (default: measured)")
    requested.add_argument("--version", dest="profile", type=_legacy_score_profile, choices=profiles,
                           help=argparse.SUPPRESS)
    cmp = sub.add_parser("compare", help="rescore saved runs alongside their original scores")
    cmp.add_argument("root", type=Path, help="runs directory")
    profile = cmp.add_mutually_exclusive_group()
    profile.add_argument("--expanded", action="store_true", help="use replayed maintenance checks")
    profile.add_argument("--historical", action="store_true", help="estimate missing test evidence from saved measurements")
    cmp.add_argument("--task", type=int, help="only runs of this task version (runs before pinned packages: 1)")
    cmp.add_argument("--batch", action="append", metavar="NAME",
                     help="only runs of this batch; give two or more to compare them (runs before batches: earlier)")
    cmp.add_argument("--by-batch", action="store_true", help="keep every batch separate instead of combining them")
    cmp.add_argument("--json", help="write detailed comparison cards")
    cmp.add_argument("--out", help="write Markdown report")
    cmp.add_argument("--html", help="write the results as a web page with charts and explanations")
    rp = sub.add_parser("report", help="Frontier Gap report from scorecard JSON files")
    rp.add_argument("scorecards", nargs="+")
    rp.add_argument("--baseline", required=True)
    rp.add_argument("--out")
    v = sub.add_parser("validate", help="prove the hidden tests catch every mutant of the reference")
    v.add_argument("--out")
    dc = sub.add_parser("doctor", help="preflight: .env key, Podman, images, harnesses, providers, key proxy")
    dc.add_argument("--combo", help="check one combination and the fixed evaluation roles")
    dc.add_argument("--runs", type=int, default=1, help="how many runs the OpenRouter balance must cover (default 1)")
    dc.add_argument("--deep", action="store_true", help="also run one real round per combo and role (costs cents)")
    dc.add_argument("--cleanup", action="store_true",
                    help="list and, on confirmation (y), remove stale fg- containers and networks")
    im = sub.add_parser("images", help="container images")
    im_sub = im.add_subparsers(dest="images_cmd", required=True)
    ib = im_sub.add_parser("build", help="build the images that are missing (agent, keyproxy, egress, scorer, evidence)")
    ib.add_argument("--only", choices=["agent", "keyproxy", "egress", "scorer", "evidence"],
                    help="build just this image, even if it exists")
    rn = sub.add_parser("run", help="run a combination end to end (design, build, change requests, reviews)")
    rn.add_argument("--combo", required=True)
    rn.add_argument("--runs", type=int, default=3, help="new runs to add (default 3); with --batch, the batch's total")
    rn.add_argument("--batch", help="bring this batch of the combination up to --runs valid runs")
    rn.add_argument("--from-step")
    rn.add_argument("--force", action="store_true", help="allow --from-step over steps that are already done")
    bt = sub.add_parser("batch", help="choose the batch scripts/run_open_evals.sh runs, or list batches")
    bt.add_argument("action", choices=["open", "list", "left"])
    bt.add_argument("combos", nargs="*")
    bt.add_argument("--default-combos", help="comma-separated, when none are named")
    bt.add_argument("--runs", type=int, help="runs per combination (default 5)")
    bt.add_argument("--resume", nargs="?", const="", metavar="NAME", help="finish an unfinished batch (default: the latest)")
    bt.add_argument("--new", action="store_true", help="start a new batch although the last one is unfinished")
    bt.add_argument("--batch", help="for left: the batch")
    bt.add_argument("--yes", action="store_true", help="accept the shown cost without being asked")
    pl = sub.add_parser("pilot", help="try the hard changes on the reference: is each neither trivial nor impossible?")
    pl.add_argument("--combos", required=True, help="comma-separated")
    pl.add_argument("--repeats", type=int, default=3, help="attempts per combination and change (default 3)")
    pl.add_argument("--changes", help="comma-separated (default: every hard change)")
    pl.add_argument("--new", action="store_true", help="start another pilot although this one exists")
    pl.add_argument("--yes", action="store_true", help="accept the shown cost without being asked")
    rs = sub.add_parser("run-step", help="re-run one step of a run directory")
    rs.add_argument("run_dir")
    rs.add_argument("step")
    rs.add_argument("--force", action="store_true", help="allow re-running a step that is already done")
    sub.add_parser("calibrate", help="check the scorer against saved projects with known results (no model calls)")
    ev = sub.add_parser("evidence", help="measure test effectiveness in offline Podman containers")
    ev.add_argument("root", type=Path, help="one tagged run or the runs directory")
    ev.add_argument("--acceptance", action="store_true", help="replay current hidden tests on CR tags")
    ev.add_argument("--batch", metavar="NAME", help="only runs of this batch")
    ev.add_argument("--jobs", type=int, default=2)
    a = p.parse_args(argv)
    sandbox.start()

    if a.cmd in PRIVATE_CMDS and not (a.cmd == "test" and a.tests) and not fg.has_private():
        return _err(fg.PRIVATE_MISSING)

    if a.cmd == "calibrate":
        from fg.calibrate import calibrate
        return calibrate(_podman_connection())
    if a.cmd == "evidence":
        from fg.evidence import batch
        from fg.run_artifacts import OtherTask
        try:
            return batch(a.root.resolve(), a.jobs, a.acceptance, _podman_connection(), a.batch)
        except OtherTask as e:
            return _err(str(e))
    if a.cmd == "test":
        from fg.runner import HIDDEN_TESTS, run_hidden_tests
        crs = [c for c in a.crs.split(",") if c]
        r = run_hidden_tests(Path(a.app_dir), crs, Path(a.tests) if a.tests else HIDDEN_TESTS,
                             previous=Path(a.previous) if a.previous else None)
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
    if a.cmd == "compare":
        from fg.batches import batch_of, finished_runs
        from fg.compare import comparison, shareable
        from fg.run_artifacts import scored_runs, task_version
        from fg.scoring import score
        if any(p and Path(p).resolve().name == "card.json" for p in (a.out, a.json, a.html)):
            return _err("choose a separate output path to preserve card.json")
        if a.html and a.historical:
            return _err("--html needs measured results; leave out --historical")
        if a.html and Path(a.html).resolve() in {Path(p).resolve() for p in (a.out, a.json) if p}:
            return _err("--html needs a path of its own")
        if a.html and (Path(a.html).is_dir() or not Path(a.html).resolve().parent.is_dir()):
            return _err(f"cannot write a page to {a.html}: it is a folder, or its folder does not exist")
        cards, used = [], []
        paths = scored_runs(finished_runs(a.root))
        batch = {p: batch_of(p) for p in paths}
        absent = sorted(set(a.batch or []) - set(batch.values()))
        if absent:
            return _err(f"no scored runs in batch {', '.join(absent)}")
        if a.batch:
            paths = [p for p in paths if batch[p] in a.batch]
        separate = a.by_batch or len(set(a.batch or [])) > 1
        versions = {p: task_version(p) for p in paths}
        if a.task is None and len(set(versions.values())) > 1:
            return _err(f"{a.root} has runs of task versions {', '.join(map(str, sorted(set(versions.values()))))}, "
                        "which cannot be compared; choose one with --task")
        for path in paths:
            if a.task is not None and versions[path] != a.task:
                continue
            card, saved = score(path, historical=a.historical, replay=a.expanded), path / "card.json"
            if saved.is_file() and json.loads(saved.read_text())["total"] != card["v1"]:
                return _err(f"{path}: original total differs from current measurements")
            card["batch"] = batch[path]
            if separate:
                card["combo"] = f"{card['combo']} [{batch[path]}]"
            cards.append(card)
            used.append(path)
        if not cards:
            return _err("no finished runs found")
        md = comparison(cards)
        if a.json:
            Path(a.json).write_text(json.dumps([shareable(c) for c in cards], indent=2) + "\n")
        if a.out:
            Path(a.out).write_text(md)
        if a.html:
            from fg.html_report import details, page
            if all(c["total"] is None and c["status"] != "below gate" for c in cards):
                print(md)
                print("no HTML page: no run has a result" + (f"; {a.html} is from an earlier comparison" if Path(a.html).exists() else ""),
                      file=sys.stderr)
                return 1
            seen = [details(p, c["status"] == "scored") for p, c in zip(used, cards)]
            Path(a.html).write_text(page(cards, seen), encoding="utf-8")
        print(md)
        return int(any(c["status"] == "incomplete" for c in cards))
    if a.cmd == "score":
        from fg.run_artifacts import OtherTask, require_scored
        try:
            require_scored(Path(a.run_dir))
        except OtherTask as e:
            return _err(str(e))
    if a.cmd == "score" and a.profile != "legacy":
        from fg.scoring import score
        if a.out and Path(a.out).resolve() == (Path(a.run_dir) / "card.json").resolve():
            return _err("choose a separate output path to preserve card.json")
        card = score(Path(a.run_dir), historical=a.profile == "historical", replay=a.profile == "expanded")
        _write(card, a.out)
        return int(card["status"] == "incomplete")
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
    if a.cmd == "images":
        return _cmd_images_build(a)
    if a.cmd == "batch":
        return _cmd_batch(a)
    if a.cmd == "run":
        return _cmd_run(a)
    if a.cmd == "run-step":
        return _cmd_run_step(a)
    if a.cmd == "pilot":
        return _cmd_pilot(a)
    return 2
