"""Compare the same attempts under the original formula and one scoring profile."""
from collections import defaultdict
from statistics import mean, variance

# Two-sided 95% Student t values by degrees of freedom: with few runs the usual "2 standard errors" is too generous.
T95 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 12: 2.18, 15: 2.13,
       20: 2.09, 30: 2.04, 60: 2.00}


def noise(groups):
    """Run-to-run standard deviation pooled over every combination with repeats, times its 95% t value (the margin
    for one run), or None without repeats. One combination's few runs alone would estimate it badly."""
    repeated = [g for g in groups if len(g) > 1]
    df = sum(len(g) - 1 for g in repeated)
    if not df:
        return None
    sd = (sum((len(g) - 1) * variance(g) for g in repeated) / df) ** .5
    return sd * T95[max(k for k in T95 if k <= df)]


def verdict(a, b, unit):
    """The gap between two groups' means, the 95% margin for it, and whether it is larger than that."""
    gap = mean(a) - mean(b)
    if unit is None or min(len(a), len(b)) < 2:
        return gap, None, "not enough runs"
    margin = unit * (1 / len(a) + 1 / len(b)) ** .5
    return gap, margin, "tie" if abs(gap) <= margin else "different"


def comparison(cards):
    if not cards or len({c["profile"] for c in cards}) != 1:
        raise ValueError("choose one scoring profile")
    profile = cards[0]["profile"]
    if len({c.get("probe") for c in cards if c["status"] == "scored"}) > 1:
        raise ValueError("cannot mix different fault inventories")
    if len({c["suite"] for c in cards if c["status"] == "scored" and c.get("suite")}) > 1:
        raise ValueError("cannot mix different acceptance inventories")
    if len({c.get("task", 1) for c in cards}) > 1:
        raise ValueError("cannot mix runs of different task versions")
    for name in ("evidence", "acceptance", "scorer"):
        by = defaultdict(list)
        for c in cards:
            if c["status"] == "scored" and (c.get("images") or {}).get(name):
                by[c["images"][name]].append(f"{c['combo']}/{c['run']}")
        if len(by) > 1:
            again = "`fg evidence`" if name == "evidence" else "`fg evidence --acceptance`" if name == "acceptance" else \
                "`fg run-step RUN score-build --force`, then `score --force`, and compare with --expanded"
            raise ValueError(f"runs were scored in different {name} images, so they cannot be compared: "
                             f"{'; '.join(f'{image[:40]} for ' + ', '.join(runs) for image, runs in sorted(by.items()))}. "
                             f"Measure them again with {again}")
    groups = defaultdict(list)
    for c in cards:
        groups[c["combo"]].append(c)
    lines = [f"# Frontier Gap scoring comparison ({profile})", ""]
    if profile == "historical":
        lines += ["Historical estimates use raw mutation scores for test strength and test file changes as",
                  "a proxy for maintenance testing. Actual fault detection by the updated tests is unknown.",
                  "See [scoring methodology](../docs/scoring.md).", ""]
    if profile == "expanded":
        lines += ["Original scores use the saved original tests. The expanded profile uses 45 replayed maintenance tests and measured",
                  "fault detection on frozen submissions. Both scoring and acceptance coverage changed.", ""]
    lines += ["Means use paired scores only. Delivery counts below-gate builds as zero and excludes incomplete",
              "measurements. Higher scores under a new formula do not indicate improved implementations.", "",
              "| Combination | Paired / attempts | Below gate | Incomplete | Original | Score | Change | Delivery |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    detail, runs, bounds, evidence = [], [], [], []
    for combo, group in sorted(groups.items()):
        paired = [c for c in group if c["total"] is not None and c["v1"] is not None]
        failed = sum(c["status"] == "below gate" for c in group)
        n = len(paired)
        row = f"| {combo} | {n}/{len(group)} | {failed} | {len(group)-n-failed} |"
        if n:
            a, b = (mean(c[k] for c in paired) for k in ("v1", "total"))
            row += f" {a:.2f} | {b:.2f} | {b-a:+.2f} | {b*n/(n+failed):.2f} |"
            if profile == "historical":
                lo, hi = (mean(c["full_range"][i] for c in paired) for i in (0, 1))
                bounds.append(f"| {combo} | {lo:.2f} | {hi:.2f} |")
            if profile != "historical":
                common = mean(c["test_strength"]["common_faults"] for c in paired) * .04
                maintenance = mean(c["maintenance"]["maintenance_tests"] for c in paired) * .05
                regression = mean(c["test_strength"]["regression_tests"] for c in paired) * .02
                evidence.append(f"| {combo} | {common:.2f} | {maintenance:.2f} | {regression:.2f} | "
                                f"{common + maintenance + regression:.2f} |")
            keys = ("correctness", "requirements", "maintainer", "static_quality",
                    "design_rubric", "code_rubric", "test_strength")
            detail.append(f"| {combo} | " + " | ".join(
                f"{mean(c['areas'][k] for c in paired):.1f}" for k in keys) + " |")
        else:
            row += " — | — | — | " + ("0.00" if failed else "—") + " |"
        lines.append(row)
        for c in sorted(group, key=lambda r: r["run"]):
            a, b = c["v1"], c["total"]
            delta = f"{b-a:+.1f}" if a is not None and b is not None else "—"
            runs.append(f"| {combo} | {c['run']} | {c['status']} | {a if a is not None else '—'} | "
                        f"{b if b is not None else '—'} | {delta} |")
    if evidence:
        lines += ["", "## Measured test effectiveness", "",
                  "Mean points earned from API fault probes. A test must observe the injected behavior and",
                  "fail where its control passed. Probes before December 25, 2026 missed storage checks and external servers.", "",
                  "| Combination | Build / 4 | Changes / 5 | Regression / 2 | Total / 11 |",
                  "|---|---:|---:|---:|---:|", *evidence]
    if bounds:
        lines += ["", "## Sensitivity to missing evidence", "",
                  "The 11 points requiring new test evidence are set to zero and then to full credit.",
                  "These bounds show the range of possible mean scores under the scoring formula.", "",
                  "| Combination | Minimum | Maximum |", "|---|---:|---:|", *bounds]
    scored = {k: [c["total"] for c in g if c["total"] is not None] for k, g in sorted(groups.items())}
    scored = {k: v for k, v in scored.items() if v}
    lines += ["", "## Certainty", "",
              "± is the 95% margin from run-to-run noise, pooled over all combinations here. A gap within its margin is",
              "a tie: do not rank those combinations. Margins do not adjust for comparing many pairs.", "", "| Combination | Runs | Score | ± | Lowest | Highest |",
              "|---|---:|---:|---:|---:|---:|"]
    unit = noise(scored.values())
    for k, v in scored.items():
        e = unit / len(v) ** .5 if unit is not None and len(v) > 1 else None
        lines.append(f"| {k} | {len(v)} | {mean(v):.1f} | {f'{e:.1f}' if e is not None else '—'} | "
                     f"{min(v):.1f} | {max(v):.1f} |")
    names = list(scored)
    if len(names) > 1:
        lines += ["", "| Pair | Gap | Margin | Verdict |", "|---|---:|---:|---|"]
        for i, x in enumerate(names):
            for y in names[i + 1:]:
                gap, margin, word = verdict(scored[x], scored[y], unit)
                lines.append(f"| {x} vs {y} | {gap:+.1f} | {f'{margin:.1f}' if margin is not None else '—'} | {word} |")
    excluded = [f"- {c['combo']} run {c['run']} ({c['status']}): {c.get('reason', '')}" for c in cards
                if c["status"] in ("invalid", "incomplete")]
    if excluded:
        lines += ["", "## Runs left out", "", *excluded]
    lines += ["", "## Mean area scores", "",
              "| Combination | Correctness | Requirements | Maintenance | Static | Design | Code | Tests |",
              "|---|---:|---:|---:|---:|---:|---:|---:|", *detail, "", "## Individual attempts", "",
              "| Combination | Run | Status | Original | Score | Change |", "|---|---:|---|---:|---:|---:|", *runs]
    return "\n".join(lines) + "\n"
