"""Frontier Gap report: per-combination area scores as % of the baseline combination."""
from __future__ import annotations

from collections import defaultdict

OUTCOMES = ["done", "budget", "stalled", "crashed", "unknown"]
AREAS = ["maintainer", "static_quality", "design_rubric", "test_strength", "code_rubric", "total"]
FINAL_AREAS = ["static_quality", "design_rubric", "code_rubric"]  # measured again on the code after the last CR


def _value(card: dict, area: str) -> float | None:
    """Only complete areas count: a partial score (CRs missing, a metric unavailable) is not comparable."""
    if area == "total":
        return card["total"]
    a = card["areas"][area]
    return a["score"] if a["complete"] else None


def _stats(values: list[float]) -> tuple[float, float] | None:
    if not values:
        return None
    mean = sum(values) / len(values)
    return mean, (max(values) - min(values)) / 2


def report(scorecards: list[dict], baseline: str) -> str:
    by_combo: dict[str, list[dict]] = defaultdict(list)
    for card in scorecards:
        by_combo[card["recorded"].get("combo") or "unknown"].append(card)
    if baseline not in by_combo:
        raise ValueError(f"baseline combo {baseline!r} has no scorecards")

    def stats(combo: str, area: str):
        scored = [c for c in by_combo[combo] if c["entry_bar"]]
        return _stats([v for c in scored if (v := _value(c, area)) is not None])

    base = {area: stats(baseline, area) for area in AREAS}
    lines = [f"# Frontier Gap report (baseline: {baseline})", "",
             "Each cell: mean ± half-range over scored runs, then % of the baseline mean.", "",
             "| combo | runs (scored) | " + " | ".join(AREAS) + " | cost $ | minutes |",
             "|---" * (len(AREAS) + 4) + "|"]
    for combo in sorted(by_combo, key=lambda c: (c != baseline, c)):
        cards = by_combo[combo]
        cells = []
        for area in AREAS:
            s, b = stats(combo, area), base[area]
            missing = sum(1 for c in by_combo[combo] if c["entry_bar"] and _value(c, area) is None)
            note = f" ({missing} incomplete)" if missing else ""
            if s is None:
                cells.append("n/a" + note)
                continue
            pct = f" ({100 * s[0] / b[0]:.0f}%)" if b and b[0] else ""
            cells.append(f"{s[0]:.1f} ± {s[1]:.1f}{pct}{note}")
        cost = [c["recorded"]["cost_usd"] for c in cards if c["recorded"].get("cost_usd") is not None]
        mins = [c["recorded"]["minutes"] for c in cards if c["recorded"].get("minutes") is not None]
        scored = sum(c["entry_bar"] for c in cards)
        extras = [f"{sum(cost) / len(cost):.2f}" if cost else "n/a", f"{sum(mins) / len(mins):.0f}" if mins else "n/a"]
        lines.append("| " + " | ".join([combo, f"{len(cards)} ({scored})", *cells, *extras]) + " |")
    lines.append("")
    for combo in sorted(by_combo, key=lambda c: (c != baseline, c)):
        cards = by_combo[combo]
        counts = {o: 0 for o in OUTCOMES}
        for c in cards:
            o = c["recorded"].get("outcome")
            counts[o if o in counts else "unknown"] += 1
        line = f"{combo} - Outcomes: {len(cards)} runs: " + ", ".join(f"{n} {o}" for o, n in counts.items() if n)
        no_tools = [str(c["recorded"].get("run")) for c in cards if c["recorded"].get("no_tools")]
        if no_tools:
            line += "; no tools: " + ", ".join(no_tools)
        lines.append(line + "  ")
    lines += ["", "## After the change requests", "",
              "The same areas measured again on the code after the last change request (not part of the total). "
              "Each cell: mean as built → mean after the changes (change), over scored runs with a complete final "
              "score.", "",
              "| combo | runs | " + " | ".join(FINAL_AREAS) + " |", "|---" * (len(FINAL_AREAS) + 2) + "|"]
    for combo in sorted(by_combo, key=lambda c: (c != baseline, c)):
        cells, counts = [], []
        for area in FINAL_AREAS:
            pairs = [(_value(c, area), f["score"]) for c in by_combo[combo]
                     if c["entry_bar"] and (f := (c.get("final") or {}).get(area)) and f["complete"]
                     and _value(c, area) is not None]
            counts.append(len(pairs))
            if not pairs:
                cells.append("n/a")
                continue
            before, after = (sum(p[i] for p in pairs) / len(pairs) for i in (0, 1))
            d = after - before
            cells.append(f"{before:.1f} → {after:.1f} ({'−' if d < 0 else '+'}{abs(d):.1f})")
        lines.append("| " + " | ".join([combo, str(max(counts)), *cells]) + " |")
    unscored = [c["recorded"] for c in scorecards if not c["entry_bar"]]
    if unscored:
        lines += ["", "Runs below the entry bar (recorded, not scored): " +
                  ", ".join(f"{r['combo']}/{r['run']} ({r['base_pass_rate']}%)" for r in unscored)]
    return "\n".join(lines) + "\n"
