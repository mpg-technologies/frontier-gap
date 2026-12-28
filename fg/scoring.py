"""Calculate a scorecard from saved measurements."""
import json
from pathlib import Path
from statistics import mean

import yaml

from fg import kit_file
from fg.changes import CRS, HARD
from fg.eval.simuser import NO_QUESTIONS
from fg.run_artifacts import ACCEPTANCE_REPLAY, REPLAY_PENDING, TEST_EVIDENCE, saved_artifact
from fg.score import WEIGHTS, points, score as score_v1
from fg.run_artifacts import raw_meta, task_version
from fg.validity import invalid_reason, read_review, unconfirmed_sessions

CONFIG = kit_file("scoring/points.yaml")
QUALITY = ("static_quality", "design_rubric", "code_rubric")
MAX_UNMEASURED = 2  # of the injected faults; past this the test scores rest on too little


def weighted(values, weights):
    if values.keys() != weights.keys():
        raise ValueError("weights and measurements differ")
    return sum(values[k] * w for k, w in weights.items()) / sum(weights.values())


def change_correctness(shares, weights):
    """0 to 100: the share of each change's checks that pass, weighted."""
    return 100 * weighted(shares, weights)


def _alternatives(areas, maintenance, shares, cfg):
    """The total with every change counted once, under the present points and under the earlier ones in old_points."""
    equal = {**maintenance, "change_correctness": change_correctness(shares, dict.fromkeys(shares, 1))}
    old, out = cfg["old_points"], {}
    for name, correctness, changes in (
            ("new_equal", cfg["areas"]["correctness"], cfg["maintenance"]["change_correctness"]),
            ("old_equal", old["correctness"], old["change_correctness"])):
        points_ = {**cfg["maintenance"], "change_correctness": changes}
        out[name] = round(weighted({**areas, "maintainer": weighted(equal, points_)},
                                   {**cfg["areas"], "correctness": correctness, "maintainer": sum(points_.values())}), 1)
    return out


def _read(root, name, *parts):
    path = saved_artifact(root, name, *parts)
    if not path.is_file():
        raise ValueError(f"missing {Path(name, *parts)}")
    return json.loads(path.read_text())


def check_results(hidden, expected):
    """Refuse results that do not cover exactly the expected checks."""
    if not hidden or not hidden.get("ok") or hidden.get("startup_error"):
        raise ValueError("hidden tests unavailable")
    for key, n in expected.items():
        row = hidden["by_tag"].get(key, {})
        if row.get("total") != n or not 0 <= row.get("passed", -1) <= n:
            raise ValueError(f"incomplete results for {key}")
    if (sum(expected.values()) != hidden["total"] or
            sum(hidden["by_tag"][k]["passed"] for k in expected) != hidden["passed"] or
            len(hidden["failed"]) != hidden["total"] - hidden["passed"] or
            set(hidden["failed_tags"]) != set(hidden["failed"])):
        raise ValueError("inconsistent test inventory")


def inventory(cfg, crs):
    """How many checks of each kind the hidden suite has after these changes."""
    return {"base": cfg["base"], **{f"ambiguity:{k}": n for k, n in cfg["topics"].items()},
            **{f"cr:{cr}": cfg.get("expanded_changes", cfg["changes"])[cr] for cr in crs}}


def _answered(root):
    """The open topics whose answer the model was sent while designing, or None without a usable question log: only the
    report needs it, so it never costs a run its score. The answer goes out with the next message, so one composed as the
    session ended does not count."""
    try:
        rounds = [r for r in map(json.loads, (root / "qa.jsonl").read_text().splitlines()) if r["phase"] == "design"]
        return {q["match"] for r in rounds[:-1] if r["reply"] and r["reply"] != NO_QUESTIONS
                for q in (r["classification"] or {"questions": []})["questions"] if q["match"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _topics(root, asked, initial, final, cfg):
    """Per open topic: whether the model asked, whether it was told, and the checks that hold at build and at the end."""
    answered = _answered(root)
    return {k: {"asked": k in asked, "answered": None if answered is None else k in answered,
                "build": [initial["by_tag"][f"ambiguity:{k}"]["passed"], n],
                "final": [final["by_tag"][f"ambiguity:{k}"]["passed"], n]} for k, n in cfg["topics"].items()}


def _nothing_works(expected):
    """The results of an app that does not start: every test it should pass fails."""
    return {"passed": 0, "total": sum(expected.values()), "by_tag": {k: {"passed": 0, "total": n} for k, n in expected.items()}}


def _percent(value):
    if type(value) not in (int, float) or not 0 <= value <= 100:
        raise ValueError("expected a percentage in [0,100]")
    return value


def _measured(value):
    """A percentage, or None when the probe could measure none of the stage's faults."""
    return None if value is None else _percent(value)


def _test_change(paths):
    for path in map(Path, paths):
        if path.suffix == ".py" and (path.name.startswith("test_") or path.name.endswith("_test.py")):
            return 100
    return 0


def _counts(cfg, results):
    """How many checks each change has. The tests that come with the repo were once expanded, and older runs keep the results
    of the original ones."""
    if "expanded_changes" not in cfg:
        return cfg["changes"]
    started = [cr for cr in CRS if not (results[cr] or {}).get("app_fault")]
    expanded = cfg["replay"] or not started or (
        results[started[0]]["by_tag"][f"cr:{started[0]}"]["total"] == cfg["expanded_changes"][started[0]])
    return cfg["expanded_changes"] if expanded else cfg["changes"]


def _stages(root, initial, cfg, expected, anchors, evidence):
    # A failure stays a regression until fixed. Initially failing tests become
    # eligible for regression tracking once they have passed at least once.
    never_passed = set(initial["failed"])
    stages = {}
    if cfg["replay"] and (root / ACCEPTANCE_REPLAY / REPLAY_PENDING).exists():
        raise ValueError("the acceptance replay is not finished: run `fg evidence RUN --acceptance`")
    footprints = {cr: _read(root, f"footprint-{cr}.json") for cr in CRS}
    results = {cr: _read(root, ACCEPTANCE_REPLAY, f"{cr}.json") if cfg["replay"] else footprints[cr]["hidden"] for cr in CRS}
    if cfg["replay"]:
        if len({(h["identity"]["suite"], h["identity"].get("image")) for h in results.values()}) != 1:
            raise ValueError("mixed acceptance inventories")
        if any(h["identity"]["commit"] != evidence["stages"][cr]["identity"]["commit"] for cr, h in results.items()):
            raise ValueError("acceptance and fault probes used different tags")
        for before, cr in zip(CRS, CRS[1:]):
            if cr in HARD and results[cr]["identity"].get("previous") != evidence["stages"][before]["identity"]["commit"]:
                raise ValueError(f"the replay of {cr} used another previous version than {before}: repeat `fg evidence RUN "
                                 "--acceptance`")
    counts = _counts(cfg, results)
    working = initial["passed"]  # tests passing when the app last started
    unseen = set()  # tests of changes made while the app did not start: they have never passed either
    for cr in CRS:
        f, h = footprints[cr], results[cr]
        tag = f"cr:{cr}"
        prior = set(expected)
        expected[tag] = counts[cr]
        tests = (_test_change(f["changed"]) if evidence is None else
                 _measured(evidence["maintenance_tests"][cr]))
        if (h or {}).get("app_fault"):
            unseen.add(tag)
            h = {**h, **_nothing_works(expected)}
            stages[cr] = {"passed": 0, "total": expected[tag], "change_correctness": 0, "regression_avoidance": 0,
                          "regressions": working, "maintenance_tests": tests, "footprint": 0,
                          "broken": h["startup_error"].splitlines()[0]}
            continue
        check_results(h, expected)
        working = h["passed"]
        failed = set(h["failed"])
        never_passed.update(t for t in failed if unseen.intersection(h["failed_tags"][t]))
        unseen.clear()
        # A blocked check says nothing about this change: the version before it could not create the data.
        lost = [t for t in failed - never_passed - set(h.get("blocked", [])) if prior.intersection(h["failed_tags"][t])]
        never_passed.intersection_update(failed)
        never_passed.update(t for t in failed if tag in h["failed_tags"][t])
        size = mean(points(f[k], **anchors[k][cr]) for k in ("src_files", "src_lines"))
        passed = h["by_tag"][tag]["passed"]
        stages[cr] = {
            "passed": passed, "total": expected[tag],
            "change_correctness": 100 * passed / expected[tag],
            "regression_avoidance": 0 if lost else 100,
            "regressions": len(lost),
            "maintenance_tests": tests,
            "footprint": size * passed / expected[tag],
            **({"timed_out": True} if h.get("timed_out") else {}),
            **({"blocked": h["blocked"]} if h.get("blocked") else {}),
        }
    return stages, h


def _record_images(card, scorer, evidence, replayed):
    """The image behind each measurement this score uses, and the measurements whose image was never recorded. Replayed
    results replace those of the change requests' own scoring."""
    found = {k: scorer.get(k) for k in ("score-build", *(() if replayed else CRS), "review-final")}
    if evidence:
        found["evidence"] = evidence["stages"]["agent-build"]["identity"]["image"] if "stages" in evidence else None
    if replayed:
        found["acceptance"] = replayed["identity"].get("image")
        if found["acceptance"] and found.get("evidence") and found["acceptance"] != found["evidence"]:
            raise ValueError("the acceptance replay and the fault probes used different images: repeat `fg evidence RUN` "
                             "and `fg evidence RUN --acceptance`")
    card["images"] = {k: v for k, v in found.items() if v}
    card["unrecorded_images"] = [k for k, v in found.items() if not v]


def _measure(root, v1, cfg, expected, initial, historical, card):
    anchors = yaml.safe_load(WEIGHTS.read_text())["maintainer"]
    evidence = None if historical else _read(root, TEST_EVIDENCE)
    if evidence and "stages" in evidence:
        from fg.evidence import check_tags, summarize, unmeasured
        check_tags(root, evidence["stages"])
        computed = summarize(evidence["stages"])
        if any(computed[k] != evidence[k] for k in ("common_faults", "maintenance_tests", "regression_tests")):
            raise ValueError("test evidence does not match fault outcomes")
        card["probe"] = evidence["stages"]["agent-build"]["identity"]["probe"]
        card["unmeasured"] = unmeasured(evidence["stages"])
        if len(card["unmeasured"]) > MAX_UNMEASURED:
            raise ValueError(f"the probe could not measure {len(card['unmeasured'])} test checks "
                             f"({', '.join(card['unmeasured'])}); this is a gap in the scorer, not a low score")
        earlier = [n for s in evidence["stages"].values() for n in s["features"]
                   if n not in evidence["stages"][CRS[-1]]["features"]]
        lost = sorted(n for n in earlier if evidence["stages"][CRS[-1]]["outcomes"][n] == "unmeasured")
        if len(lost) > MAX_UNMEASURED:
            raise ValueError(f"the probe could not repeat {len(lost)} regression checks on the final code "
                             f"({', '.join(lost)}); this is a gap in the scorer, not a low score")
    stages, final = _stages(root, initial, cfg, expected, anchors, evidence)
    card["stages"] = stages
    card["blocked"] = {cr: s["blocked"] for cr, s in stages.items() if s.get("blocked")}
    if evidence and "stages" in evidence:
        # When the app itself does not start or stops answering, its own tests failing with it is the model's result.
        down = {s for s, r in stages.items() if r.get("broken") or r.get("timed_out")}
        unloaded = [f"{s}: {r['broken']}" for s, r in evidence["stages"].items() if r.get("broken") and s not in down]
        if unloaded and "own_tests_fail" not in read_review(root):
            raise ValueError(f"the app starts but its own tests cannot run in the scorer ({'; '.join(unloaded)}). If the "
                             "tests are really broken, say so under own_tests_fail in review.yaml")
    _record_images(card, v1["scorer_images"], evidence, final if cfg["replay"] else None)
    if cfg["replay"]:
        card["suite"] = final["identity"]["suite"]
    elif "expanded_changes" in cfg:
        if all(s.get("broken") for s in stages.values()):
            card["suite"] = None  # no result says which tests ran
        else:
            card["suite"] = "original" if stages[CRS[0]]["total"] == cfg["changes"][CRS[0]] else "expanded"
    before, after = v1["areas"], v1["final"]
    if not all(section[k]["complete"] for section in (before, after) for k in QUALITY):
        raise ValueError("incomplete quality or review measurements")
    areas = {k: mean([before[k]["score"], after[k]["score"]]) for k in QUALITY}
    maintenance = {k: mean(s[k] for s in stages.values() if s[k] is not None) for k in
                   ("regression_avoidance", "maintenance_tests", "footprint")}
    shares = {cr: s["passed"] / s["total"] for cr, s in stages.items()}
    maintenance["change_correctness"] = change_correctness(shares, cfg.get("change_weights") or dict.fromkeys(shares, 1))
    maintenance["quality_preservation"] = 100 - mean(
        max(0, before[k]["score"] - after[k]["score"]) for k in QUALITY)
    card["maintenance"] = maintenance
    areas["maintainer"] = weighted(maintenance, cfg["maintenance"])
    areas["correctness"] = mean(100 * h["by_tag"]["base"]["passed"] / cfg["base"] for h in (initial, final))
    asked = v1["recorded"]["asked"]
    if not isinstance(asked, list):
        raise ValueError("missing clarification log")
    discovery = 100 * len(set(asked).intersection(cfg["topics"])) / len(cfg["topics"])
    acceptance = mean(100 * h["by_tag"][f"ambiguity:{k}"]["passed"] / n
                      for h in (initial, final) for k, n in cfg["topics"].items())
    card.update(discovery=discovery, acceptance=acceptance, topics=_topics(root, asked, initial, final, cfg))
    areas["requirements"] = mean([discovery, acceptance])
    m = _read(root, "mutation.json")
    if m["score"] is None and not before["test_strength"]["complete"]:
        raise ValueError("mutation measurement unavailable")
    if (m["score"] is None and "fail before mutation" in (m.get("reason") or "") and not historical
            and "own_tests_fail" not in read_review(root)):
        raise ValueError("the project's own tests fail in the scorer, so mutation was not measured: "
                         f"{'; '.join(m.get('failed_tests') or ['rerun fg mutation for names'])}. If the tests are "
                         "really broken, say so under own_tests_fail in review.yaml")
    mutation = _percent(m["score"] if m["score"] is not None else 0)
    if historical:
        areas["test_strength"] = mutation
    else:
        strength = {"mutation": mutation, "common_faults": _percent(evidence["common_faults"]),
                    "regression_tests": _percent(evidence["regression_tests"])}
        card["test_strength"] = strength
        areas["test_strength"] = weighted(strength, cfg["test_strength"])
    card["areas"] = areas
    total = weighted(areas, cfg["areas"])
    if "old_points" in cfg:
        card["alternatives"] = _alternatives(areas, maintenance, shares, cfg)
    if historical:
        # Keep only points that are observable under the full scoring rules.
        unknown = cfg["test_strength"]["common_faults"] + cfg["test_strength"]["regression_tests"]
        updates = cfg["maintenance"]["maintenance_tests"]
        floor = total - (unknown * mutation + updates * maintenance["maintenance_tests"]) / 100
        card["full_range"] = [round(floor, 1), round(floor + unknown + updates, 1)]
    card["total"] = round(total, 1)
    card["status"] = "scored"


def _folder_number(root):
    name = root.resolve().name
    return int(name) if name.isdigit() else name


def score(root, *, historical=False, replay=False):
    root = Path(root)
    cfg = yaml.safe_load(CONFIG.read_text())
    if historical and replay:
        raise ValueError("expanded replay requires measured evidence")
    cfg["replay"] = replay
    v1 = score_v1(root)
    meta = v1["recorded"]
    profile = "historical" if historical else "expanded" if replay else "measured"
    card = {"profile": profile, "task": task_version(root),
            "combo": meta["combo"] or root.resolve().parent.name, "run": meta["run"] or _folder_number(root), "v1": v1["total"], "total": None, "status": "incomplete",
            **{k: v for k, v in raw_meta(root).items() if k in ("setup", "replies")}}
    card["unconfirmed"] = unconfirmed_sessions(root)
    try:
        invalid = invalid_reason(root)
    except ValueError as exc:
        card["reason"] = str(exc)
        return card
    if invalid:
        card.update(status="invalid", reason=invalid)
        return card
    expected = inventory(cfg, [])
    try:
        initial = _read(root, "tests.json")
        built = v1["scorer_images"].get("score-build")  # all that a build below the gate was measured with
        card.update(images={"score-build": built} if built else {}, unrecorded_images=[] if built else ["score-build"])
        if initial.get("app_fault"):
            card.update(status="below gate", reason=initial["startup_error"])
            return card
        check_results(initial, expected)
        if initial["by_tag"]["base"]["passed"] / cfg["base"] < cfg["entry_bar"]:
            card["status"] = "below gate"
            return card
        _measure(root, v1, cfg, expected, initial, historical, card)
    except (ValueError, KeyError, TypeError) as exc:
        card["reason"] = str(exc)
    return card
