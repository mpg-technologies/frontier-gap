"""Compare the same attempts under the original formula and one scoring profile."""
from collections import defaultdict
from statistics import mean


def comparison(cards):
    if not cards or len({c["profile"] for c in cards}) != 1:
        raise ValueError("choose one scoring profile")
    profile = cards[0]["profile"]
    if len({c.get("probe") for c in cards if c["status"] == "scored"}) > 1:
        raise ValueError("cannot mix different fault inventories")
    if len({c.get("suite") for c in cards if c["status"] == "scored"}) > 1:
        raise ValueError("cannot mix different acceptance inventories")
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
                  "fail where its control passed. Direct storage checks and external servers can escape detection.", "",
                  "| Combination | Build / 4 | Changes / 5 | Regression / 2 | Total / 11 |",
                  "|---|---:|---:|---:|---:|", *evidence]
    if bounds:
        lines += ["", "## Sensitivity to missing evidence", "",
                  "The 11 points requiring new test evidence are set to zero and then to full credit.",
                  "These bounds show the range of possible mean scores under the scoring formula.", "",
                  "| Combination | Minimum | Maximum |", "|---|---:|---:|", *bounds]
    lines += ["", "## Mean area scores", "",
              "| Combination | Correctness | Requirements | Maintenance | Static | Design | Code | Tests |",
              "|---|---:|---:|---:|---:|---:|---:|---:|", *detail, "", "## Individual attempts", "",
              "| Combination | Run | Status | Original | Score | Change |", "|---|---:|---|---:|---:|---:|", *runs]
    return "\n".join(lines) + "\n"
