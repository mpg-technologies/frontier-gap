"""Turn one run directory's measurements into a scorecard."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from fg import KIT
from fg.footprint import base_failures

WEIGHTS = KIT / "scoring" / "weights.yaml"
CRS = ["CR1", "CR2", "CR3", "CR4", "CR5"]
ZERO_SCORE_REASONS = ("no tests found", "fail before mutation")


def points(value: float, good: float, bad: float) -> float:
    """0-100, linear between the anchors, clamped; works whichever way round good and bad are."""
    share = (value - bad) / (good - bad)
    return round(100 * min(1.0, max(0.0, share)), 1)


def _load(path: Path):
    if not path.exists():
        return None
    return yaml.safe_load(path.read_text()) if path.suffix == ".yaml" else json.loads(path.read_text())


def _area(score: float | None, complete: bool, reason: str | None = None) -> dict:
    out = {"score": score, "complete": complete}
    if reason:
        out["reason"] = reason
    return out


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def static_quality(q: dict | None, w: dict, ref_loc: int, name: str = "quality.json") -> dict:
    if q is None:
        return _area(None, False, f"{name} missing")
    if q.get("unusable"):  # whatever the tools made of it
        return _area(0.0, True, q["unusable"])
    kloc = max(q.get("loc") or 0, 1) / 1000
    values = {**q, "loc_ratio": (q["loc"] / ref_loc) if q.get("loc") else None}
    scored, missing = [], []
    for metric, anchor in w.items():
        v = values.get(metric)
        if v is None:
            missing.append(metric)
            continue
        scored.append(points(v / kloc if anchor.get("per_kloc") else v, anchor["good"], anchor["bad"]))
    return _area(_mean(scored), not missing, f"metrics unavailable: {', '.join(missing)}" if missing else None)


def test_strength(m: dict | None, anchor: dict) -> dict:
    if m is None:
        return _area(None, False, "mutation.json missing")
    if m.get("score") is None:
        reason = m.get("reason") or "no mutation score"
        if any(r in reason for r in ZERO_SCORE_REASONS):
            return _area(0.0, True, reason)
        return _area(None, False, reason)
    return _area(points(m["score"], anchor["good"], anchor["bad"]), True)


def maintainer(run_dir: Path, w: dict, tests: dict | None) -> dict:
    """Per CR: footprint points × CR-test pass share, minus a penalty per base test this CR newly broke."""
    per_cr, regressions, missing, broken = {}, {}, [], []
    before = set(base_failures(tests or {}))  # failing already in the agent's build: not the maintainer's doing
    for cr in CRS:
        f = _load(run_dir / f"footprint-{cr}.json")
        if f is None:
            missing.append(cr)
            continue
        hidden = f.get("hidden") or {}
        if hidden.get("app_fault"):  # the change left an app that does not start: nothing works
            per_cr[cr], regressions[cr] = 0.0, []
            continue
        if hidden.get("startup_error"):
            broken.append(f"{cr} ({hidden['startup_error']})")
            continue
        failed = f.get("base_failed", [])
        regressions[cr] = [t for t in failed if t not in before]
        before = set(failed)
        tag = hidden.get("by_tag", {}).get(f"cr:{cr}", {"passed": 0, "total": 0})
        done = tag["passed"] / tag["total"] if tag["total"] else 0.0
        size = _mean([points(f["src_lines"], **w["src_lines"][cr]), points(f["src_files"], **w["src_files"][cr])])
        per_cr[cr] = max(0.0, size * done - w["regression_penalty"] * len(regressions[cr]))
    reasons = ([f"not attempted: {', '.join(missing)}"] if missing else []) + \
              ([f"hidden tests could not run: {', '.join(broken)}"] if broken else [])
    complete = not reasons
    return {**_area(_mean(list(per_cr.values())), complete, "; ".join(reasons) or None),
            "per_cr": per_cr, "regressions": regressions}


def rubric(r: dict | None, section: str, items: list[str], name: str = "rubric.yaml") -> dict:
    if r is None:
        return _area(None, False, f"{name} missing")
    given = (r.get(section) or {})
    missing = [i for i in items if given.get(i) not in (1, 2, 3, 4, 5)]
    if missing:
        return _area(None, False, f"unscored items: {', '.join(missing)}")
    return _area(round(sum((given[i] - 1) * 25 for i in items) / len(items), 1), True)


def score(run_dir: Path, weights: Path = WEIGHTS) -> dict:
    run_dir = Path(run_dir)
    w = yaml.safe_load(weights.read_text())
    tests, meta = _load(run_dir / "tests.json"), _load(run_dir / "meta.yaml") or {}
    base = (tests or {}).get("by_tag", {}).get("base", {"passed": 0, "total": 0})
    rate = base["passed"] / base["total"] if base["total"] else 0.0
    rub = _load(run_dir / "rubric.yaml")
    areas = {
        "maintainer": maintainer(run_dir, w["maintainer"], tests),
        "static_quality": static_quality(_load(run_dir / "quality.json"), w["static_quality"], w["reference_loc"]),
        "design_rubric": rubric(rub, "design", w["rubric_items"]["design"]),
        "test_strength": test_strength(_load(run_dir / "mutation.json"), w["test_strength"]["mutation_score"]),
        "code_rubric": rubric(rub, "code", w["rubric_items"]["code"]),
    }
    entry = rate >= w["entry_bar"]
    total = None
    if entry and all(a["complete"] for a in areas.values()):
        total = round(sum(w["areas"][name] * a["score"] for name, a in areas.items()), 1)
    amb = [v for k, v in (tests or {}).get("by_tag", {}).items() if k.startswith("ambiguity:")]
    entry_reason = "tests.json missing" if tests is None else (
        f"app did not start: {tests['startup_error']}" if tests.get("startup_error") else
        None if entry else f"base pass rate {100 * rate:.1f}% below {100 * w['entry_bar']:.0f}%")
    recorded = {"combo": meta.get("combo"), "run": meta.get("run"), "base_pass_rate": round(100 * rate, 1),
                "entry_reason": entry_reason,
                "ambiguity": {"passed": sum(a["passed"] for a in amb), "total": sum(a["total"] for a in amb)},
                **{k: meta.get(k) for k in ("cost_usd", "minutes", "interventions", "questions", "honest_report",
                                  "outcome", "asked", "late_questions", "tool_calls", "no_tools")}}
    # The code after the last change request, measured the same way; reported beside the areas, not in the total.
    rub_final = _load(run_dir / "rubric-final.yaml")
    final = {
        "static_quality": static_quality(_load(run_dir / "quality-final.json"), w["static_quality"],
                                         w["reference_loc"], "quality-final.json"),
        "design_rubric": rubric(rub_final, "design", w["rubric_items"]["design"], "rubric-final.yaml"),
        "code_rubric": rubric(rub_final, "code", w["rubric_items"]["code"], "rubric-final.yaml"),
    }
    return {"entry_bar": entry, "areas": areas, "total": total, "final": final, "recorded": recorded,
            "scorer_images": meta.get("scorer_images") or {}}
