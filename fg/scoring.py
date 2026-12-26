"""Calculate a scorecard from saved measurements."""
import json
from pathlib import Path
from statistics import mean

import yaml

from fg.run_artifacts import ACCEPTANCE_REPLAY, TEST_EVIDENCE, saved_artifact
from fg.score import CRS, WEIGHTS, points, score as score_v1
from fg.run_artifacts import task_version
from fg.validity import invalid_reason, read_review

CONFIG = WEIGHTS.with_name("points.yaml")
QUALITY = ("static_quality", "design_rubric", "code_rubric")
MAX_UNMEASURED = 2  # of the 16 injected faults; past this the test scores rest on too little


def weighted(values, weights):
    if values.keys() != weights.keys():
        raise ValueError("weights and measurements differ")
    return sum(values[k] * w for k, w in weights.items()) / sum(weights.values())


def _read(root, name, *parts):
    path = saved_artifact(root, name, *parts)
    if not path.is_file():
        raise ValueError(f"missing {Path(name, *parts)}")
    return json.loads(path.read_text())


def _check(hidden, expected):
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


def _stages(root, initial, cfg, expected, anchors, evidence):
    # A failure stays a regression until fixed. Initially failing tests become
    # eligible for regression tracking once they have passed at least once.
    never_passed = set(initial["failed"])
    stages = {}
    suite = None
    counts = None
    for cr in CRS:
        f = _read(root, f"footprint-{cr}.json")
        h = f["hidden"]
        if cfg["replay"]:
            h = _read(root, ACCEPTANCE_REPLAY, f"{cr}.json")
            if suite is not None and h["identity"]["suite"] != suite:
                raise ValueError("mixed acceptance inventories")
            suite = h["identity"]["suite"]
            if h["identity"]["commit"] != evidence["stages"][cr]["identity"]["commit"]:
                raise ValueError("acceptance and fault probes used different tags")
        tag = f"cr:{cr}"
        if counts is None:
            expanded = cfg["replay"] or h["by_tag"][tag]["total"] == cfg["expanded_changes"][cr]
            counts = cfg["expanded_changes"] if expanded else cfg["changes"]
        prior = set(expected)
        expected[tag] = counts[cr]
        _check(h, expected)
        failed = set(h["failed"])
        lost = [t for t in failed - never_passed if prior.intersection(h["failed_tags"][t])]
        never_passed.intersection_update(failed)
        never_passed.update(t for t in failed if tag in h["failed_tags"][t])
        size = mean(points(f[k], **anchors[k][cr]) for k in ("src_files", "src_lines"))
        passed = h["by_tag"][tag]["passed"]
        tests = (_test_change(f["changed"]) if evidence is None else
                 _measured(evidence["maintenance_tests"][cr]))
        stages[cr] = {
            "passed": passed, "total": expected[tag],
            "change_correctness": 100 * passed / expected[tag],
            "regression_avoidance": 0 if lost else 100,
            "regressions": len(lost),
            "maintenance_tests": tests,
            "footprint": size * passed / expected[tag],
        }
    return stages, h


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
                   if n not in evidence["stages"]["CR5"]["features"]]
        lost = sorted(n for n in earlier if evidence["stages"]["CR5"]["outcomes"][n] == "unmeasured")
        if len(lost) > MAX_UNMEASURED:
            raise ValueError(f"the probe could not repeat {len(lost)} regression checks on the final code "
                             f"({', '.join(lost)}); this is a gap in the scorer, not a low score")
    stages, final = _stages(root, initial, cfg, expected, anchors, evidence)
    card["stages"] = stages
    if cfg["replay"]:
        card["suite"] = final["identity"]["suite"]
    else:
        card["suite"] = "original" if stages["CR1"]["total"] == cfg["changes"]["CR1"] else "expanded"
    before, after = v1["areas"], v1["final"]
    if not all(section[k]["complete"] for section in (before, after) for k in QUALITY):
        raise ValueError("incomplete quality or review measurements")
    areas = {k: mean([before[k]["score"], after[k]["score"]]) for k in QUALITY}
    maintenance = {k: mean(s[k] for s in stages.values() if s[k] is not None) for k in
                   ("change_correctness", "regression_avoidance", "maintenance_tests", "footprint")}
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
    card.update(discovery=discovery, acceptance=acceptance)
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
    if historical:
        # Keep only points that are observable under the full scoring rules.
        unknown = cfg["test_strength"]["common_faults"] + cfg["test_strength"]["regression_tests"]
        updates = cfg["maintenance"]["maintenance_tests"]
        floor = total - (unknown * mutation + updates * maintenance["maintenance_tests"]) / 100
        card["full_range"] = [round(floor, 1), round(floor + unknown + updates, 1)]
    card["total"] = round(total, 1)
    card["status"] = "scored"


def score(root, *, historical=False, replay=False):
    root = Path(root)
    cfg = yaml.safe_load(CONFIG.read_text())
    if historical and replay:
        raise ValueError("expanded replay requires measured evidence")
    cfg["replay"] = replay
    v1 = score_v1(root)
    meta = v1["recorded"]
    profile = "historical" if historical else "expanded" if replay else "measured"
    card = {"profile": profile, "task": task_version(root), "combo": meta["combo"],
            "run": meta["run"], "v1": v1["total"], "total": None, "status": "incomplete"}
    try:
        invalid = invalid_reason(root)
    except ValueError as exc:
        card["reason"] = str(exc)
        return card
    if invalid:
        card.update(status="invalid", reason=invalid)
        return card
    expected = {"base": cfg["base"], **{f"ambiguity:{k}": n for k, n in cfg["topics"].items()}}
    try:
        initial = _read(root, "tests.json")
        _check(initial, expected)
        if initial["by_tag"]["base"]["passed"] / cfg["base"] < cfg["entry_bar"]:
            card["status"] = "below gate"
            return card
        _measure(root, v1, cfg, expected, initial, historical, card)
    except (ValueError, KeyError, TypeError) as exc:
        card["reason"] = str(exc)
    return card
