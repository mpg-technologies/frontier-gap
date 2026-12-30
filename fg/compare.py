"""Compare the same attempts under the original formula and one scoring profile."""
from collections import Counter, defaultdict
from itertools import combinations
from statistics import mean, variance

import yaml

from fg.scoring import CONFIG

# Two-sided 95% Student t values by degrees of freedom: with few runs the usual "2 standard errors" is too generous.
T95 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 12: 2.18, 15: 2.13,
       20: 2.09, 30: 2.04, 60: 2.00}


def delivered(card):
    """What an attempt delivered: its score, or zero for a build below the gate. None if nothing fair was measured."""
    return card["total"] if card["total"] is not None else 0.0 if card["status"] == "below gate" else None


def welch(*groups):
    """The 95% margin of the difference between two means, each group with its own spread (Welch), or of one mean
    alone. None when a group has too few runs or nothing varies: no spread seen is not proof of none."""
    if min(map(len, groups)) < 2:
        return None
    parts = [(variance(g) / len(g), len(g) - 1) for g in groups]
    total = sum(v for v, _ in parts)
    if not total:
        return None
    df = max(1, total ** 2 / sum(v ** 2 / n for v, n in parts))  # rounding can put it just below 1
    return T95[max(k for k in T95 if k <= df)] * total ** .5


def verdict(a, b):
    """The gap between two groups' means, the 95% margin for it, and whether the gap is larger than that."""
    gap, margin = mean(a) - mean(b), welch(a, b)
    return gap, margin, "different" if margin is not None and abs(gap) > margin else "inconclusive"


# The score, and the two totals every card carries beside it: how a verdict looks if hard changes did not count double.
WEIGHTINGS = {"total": "the score", "new_equal": "new points", "old_equal": "old points"}


def _under(card, weighting):
    """What an attempt delivered under one weighting."""
    value = delivered(card)
    return value if card["total"] is None or weighting == "total" else card["alternatives"][weighting]


def weights_note(a, b, x="a", y="b"):
    """Who is ahead under each weighting for the attempts of two combinations, and whether that depends on it."""
    ahead = {}
    for key in WEIGHTINGS:
        gap, _, word = verdict(*([_under(c, key) for c in group if delivered(c) is not None] for group in (a, b)))
        ahead[key] = word if word == "inconclusive" else f"{x if gap > 0 else y} ahead"
    clear = [label for key, label in WEIGHTINGS.items() if ahead[key] != "inconclusive"]
    return ahead, ("same" if len(set(ahead.values())) == 1 else
                   "reversed" if len({w for w in ahead.values() if w != "inconclusive"}) > 1 else
                   f"holds only with {' and '.join(clear)}")


def _other_weights(groups, names):
    """One row per pair."""
    rows = []
    for x, y in combinations(names, 2):
        ahead, note = weights_note(groups[x], groups[y], x, y)
        rows.append(f"| {x} vs {y} | {' | '.join(ahead.values())} | {note} |")
    return rows


RESCORE = "`fg run-step RUN score-build --force`, then `fg run-step RUN score`"
# How to repeat each measurement for free. Those of a change request are replaced by a replay: running its step again
# would pay for new sessions.
REMEASURE = {"score-build": RESCORE, "review-final": RESCORE, "evidence": "`fg evidence RUN`",
             "acceptance": "`fg evidence RUN --acceptance`"}


# The rules the brief leaves open, in the order of the report. The tests in use name them.
OPEN_RULES = yaml.safe_load(CONFIG.read_text()).get("topic_names", {})


def _holds(topic, when):
    passed, total = topic[when]
    return passed == total


def _open_rules(groups):
    """How many runs follow each open rule in the final code, and which ones do not although they were told."""
    rows, told, unlogged = [], [], []
    for combo, group in sorted(groups.items()):
        cards = sorted((c for c in group if c.get("topics")), key=lambda c: c["run"])
        if not cards:
            continue
        rows.append(f"| {combo} | " + " | ".join(
            f"{sum(_holds(c['topics'][k], 'final') for c in cards)}/{len(cards)}" for k in OPEN_RULES) + " |")
        for c in cards:
            if any(t["answered"] is None for t in c["topics"].values()):
                unlogged.append(f"{combo} run {c['run']}")
            missed = [f"{k} ({'held at build, failed' if _holds(t, 'build') else 'failed at build and'} in the final code)"
                      for k, t in c["topics"].items() if t["answered"] and not _holds(t, "final")]
            if missed:
                told.append(f"- {combo} run {c['run']}: {', '.join(missed)}")
    if not rows or not OPEN_RULES:
        return []
    lines = ["", "## Rules the brief leaves open", "",
             "Runs whose final code passes every check of a rule the model had to ask about, of the runs with a score. A model",
             "can follow a rule without asking. The points for asking and for following a rule are separate.", "",
             "| Combination | " + " | ".join(f"{name} ({k})" for k, name in OPEN_RULES.items()) + " |",
             "|---|" + "---:|" * len(OPEN_RULES), *rows]
    if told:
        lines += ["", "Answer supplied, final checks failed. The model asked and was told. This does not show why: read the run's",
                  "`docs/design.md`.", "", *told]
    if unlogged:
        lines += ["", f"Whether an answer was supplied is unknown, because there is no usable question log: {', '.join(unlogged)}"]
    return lines


def _refuse_other_setups(cards):
    """Runs compared with each other must differ only in what is compared. A combination has one setup. Between
    combinations the model, provider and reply limit differ, but not the version of a shared harness or what follows
    a cut-off."""
    seen = {}
    for c in cards:
        s, name = c.get("setup"), f"{c['combo']} run {c['run']}"
        parts = [((c["combo"], k), k, v) for k, v in (s or {}).items()]
        parts.append(("recorded", "setup", bool(s)))
        if s:
            tool = s["harness"].split()[0]
            parts += [("continue", "continue", s["continue"]), ((tool, "harness"), "harness", s["harness"])]
        for scope, part, value in parts:
            first, other = seen.setdefault(scope, (value, name))
            if first != value:
                raise ValueError(f"runs were made under different setups, so they cannot be compared: {part} differs between "
                                 f"{other} and {name}")


def _reply_limits(cards):
    """What each combination asked for and got, and where a cut-off or an overrun may have cost it something."""
    groups, notes, rows = defaultdict(list), [], []
    for c in sorted(cards, key=lambda c: (c["combo"], c["run"])):
        if c.get("replies"):
            groups[c["combo"]].append(c)
    for combo, group in groups.items():
        replies = [r for c in group for r in c["replies"].values()]
        limit = replies[0]["limit"]
        rows.append(f"| {combo} | {f'{limit:,}' if limit else 'its default'} | "
                    f"{sum(r['cut'] for r in replies)} | {sum(r['continued'] for r in replies)} | "
                    f"{sum(r['ended'] in ('length', 'unclear') for r in replies)} | {sum(r['minutes'] for r in replies) / len(group):.1f} |")
        for c in group:
            for step, r in c["replies"].items():
                where = f"- {combo} run {c['run']} {step}:"
                notes += [f"{where} last reply cut off"] if r["ended"] == "length" else []
                notes += [f"{where} last reply cut off, by its limit or a full context"] if r["ended"] == "unclear" else []
                notes += [f"{where} the context was full"] if r["ended"] == "context" else []
                notes += [f"{where} {r['over_minutes']} minutes over its time limit"] if r["over_minutes"] else []
                notes += [f"{where} ${r['over_usd']:.2f} over its cost limit"] if r["over_usd"] else []
    if not rows:
        return []
    lines = ["", "## Reply limits", "",
             "The longest single reply each combination asked for: its provider's published limit, or its harness's maximum if that is",
             "lower. Pi asks for less when the context has no room for it. Neither harness logs the limit it sends; what they send was",
             "checked offline. A reply cut off at the limit is first left to the harness. If it stays cut off, the model is asked to",
             "continue, without a penalty and within the same time and cost limits. Claude Code's cut-offs",
             "can include some that a full context caused and it recovered from, because it reports both alike. GPT, as the simulated",
             "user and reviewer, runs on Codex at its default limit, and a cut-off there would not show.", "",
             "| Combination | Limit | Replies cut off | Asked to continue | Left cut off | Minutes per run |",
             "|---|---:|---:|---:|---:|---:|", *rows]
    return lines + (["", *notes] if notes else [])


def shareable(card):
    """The card with counts instead of the names of hidden tests and faults: a report must not give private tests away."""
    count = {"blocked": lambda b: {cr: len(names) for cr, names in b.items()}, "unmeasured": len}
    card = {k: count[k](v) if k in count and v is not None else v for k, v in card.items()}
    if card.get("stages"):
        card["stages"] = {cr: {k: len(v) if k == "blocked" else v for k, v in s.items()} for cr, s in card["stages"].items()}
    return card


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
    counted = [c for c in cards if c["status"] in ("scored", "below gate")]
    _refuse_other_setups(counted)
    for name in dict.fromkeys(k for c in counted for k in c.get("images") or {}):
        by = defaultdict(list)
        for c in counted:
            if (c.get("images") or {}).get(name):
                by[c["images"][name]].append(f"{c['combo']}/{c['run']}")
        if len(by) > 1:
            again = REMEASURE.get(name, "`fg evidence RUN --acceptance`, and compare with --expanded")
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
        points = yaml.safe_load(CONFIG.read_text())
        lines += ["Original scores use the saved original tests. The expanded profile uses "
                  f"{sum((points.get('expanded_changes') or points['changes']).values())} replayed maintenance tests and measured",
                  "fault detection on frozen submissions. Both scoring and acceptance coverage changed.", ""]
    lines += ["Delivery counts every fair attempt: a build below the gate is zero. Invalid and incomplete runs are left out.",
              "± is the 95% margin of delivery from that combination's own runs. The last column covers successful runs only,",
              "so it does not show how often a combination fails. Higher scores under a new formula do not indicate improved",
              "implementations.", "",
              "| Combination | Attempts | Scored | Below gate | Invalid | Incomplete | Delivery | ± | Lowest | Highest | "
              "Score when successful |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    delivery, original, detail, runs, bounds, evidence = {}, [], [], [], [], []
    for combo, group in sorted(groups.items()):
        scored = [c for c in group if c["total"] is not None]
        count = Counter(c["status"] for c in group)
        values = [d for d in map(delivered, group) if d is not None]
        cells = ["—"] * 5
        if values:
            delivery[combo] = values
            margin = welch(values)
            cells = [f"{mean(values):.1f}", "—" if margin is None else f"{margin:.1f}", f"{min(values):.1f}",
                     f"{max(values):.1f}", f"{mean(c['total'] for c in scored):.1f}" if scored else "—"]
        lines.append(f"| {combo} | {len(group)} | {len(scored)}/{len(group)} | {count['below gate']} | "
                     f"{count['invalid']} | {count['incomplete']} | " + " | ".join(cells) + " |")
        paired = [c for c in scored if c["v1"] is not None]
        if paired:
            a, b = (mean(c[k] for c in paired) for k in ("v1", "total"))
            original.append(f"| {combo} | {len(paired)} | {a:.2f} | {b:.2f} | {b-a:+.2f} |")
        if scored:
            if profile == "historical":
                lo, hi = (mean(c["full_range"][i] for c in scored) for i in (0, 1))
                bounds.append(f"| {combo} | {lo:.2f} | {hi:.2f} |")
            else:
                common = mean(c["test_strength"]["common_faults"] for c in scored) * .04
                maintenance = mean(c["maintenance"]["maintenance_tests"] for c in scored) * .05
                regression = mean(c["test_strength"]["regression_tests"] for c in scored) * .02
                evidence.append(f"| {combo} | {common:.2f} | {maintenance:.2f} | {regression:.2f} | "
                                f"{common + maintenance + regression:.2f} |")
            keys = ("correctness", "requirements", "maintainer", "static_quality",
                    "design_rubric", "code_rubric", "test_strength")
            detail.append(f"| {combo} | " + " | ".join(
                f"{mean(c['areas'][k] for c in scored):.1f}" for k in keys) + " |")
        for c in sorted(group, key=lambda r: r["run"]):
            a, b = c["v1"], c["total"]
            delta = f"{b-a:+.1f}" if a is not None and b is not None else "—"
            runs.append(f"| {combo} | {c['run']} | {c['status']} | {a if a is not None else '—'} | "
                        f"{b if b is not None else '—'} | {delta} |")
    lines += _open_rules(groups)
    lines += _reply_limits(cards)
    names = list(delivery)
    if len(names) > 1:
        lines += ["", "## Which combinations differ", "",
                  "Gaps are in delivery. `different` means the gap is larger than its 95% margin. `inconclusive` does not mean",
                  "equal: these runs cannot tell the two apart. Margins are not adjusted for comparing many pairs.", "",
                  "| Pair | Gap | Margin | Verdict |", "|---|---:|---:|---|"]
        for x, y in combinations(names, 2):
            gap, margin, word = verdict(delivery[x], delivery[y])
            lines.append(f"| {x} vs {y} | {gap:+.1f} | {'—' if margin is None else f'{margin:.1f}'} | {word} |")
        if any("alternatives" in c for c in counted):
            lines += ["", "## Verdicts under other weights", "",
                      "The score counts hard changes double. The other two totals come from the same attempts and count every change",
                      "once: with the present points, and with the earlier ones.", "",
                      "| Pair | The score | New points, equal | Old points, equal | Depends on the weights |", "|---|---|---|---|---|",
                      *_other_weights(groups, names)]
    if original:
        lines += ["", "## Against the original formula", "", "Only runs with both scores.", "",
                  "| Combination | Paired | Original | Score | Change |", "|---|---:|---:|---:|---:|", *original]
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
    excluded = [f"- {c['combo']} run {c['run']} ({c['status']}): {c.get('reason', '')}" for c in cards
                if c["status"] in ("invalid", "incomplete")]
    if excluded:
        lines += ["", "## Runs left out", "", *excluded]
    unverified = [f"- {c['combo']} run {c['run']}: provider unconfirmed for {', '.join(c['unconfirmed'])}"
                  for c in cards if c.get("unconfirmed")]
    unrecorded = [f"{c['combo']} run {c['run']}" for c in cards if c.get("unconfirmed") is None]
    if unrecorded:
        unverified.append(f"- provider not recorded: {', '.join(unrecorded)}")
    imageless = defaultdict(list)
    for c in counted:
        if c.get("unrecorded_images"):
            imageless[", ".join(c["unrecorded_images"])].append(f"{c['combo']} run {c['run']}")
    unverified += [f"- image not recorded for {names}: {', '.join(runs_)}" for names, runs_ in imageless.items()]
    blocked = [f"{c['combo']} run {c['run']} ({cr}: {len(tests)})" for c in counted
               for cr, tests in (c.get("blocked") or {}).items()]
    if unverified or blocked:
        lines += ["", "## Not verified"]
    if unverified:
        lines += ["", "Nothing confirms which provider answered these sessions, or that these measurements were made with the same",
                  "scorer image. That alone does not exclude a run.", "", *unverified]
    if blocked:
        lines += ["", "Blocked checks count as failed, but the fault may be older than the change: the version before it could not",
                  "create the data they need.", "", f"- Blocked checks: {'; '.join(blocked)}. Their names are in each run's scorecard.json."]
    lines += ["", "## Mean area scores", "",
              "| Combination | Correctness | Requirements | Maintenance | Static | Design | Code | Tests |",
              "|---|---:|---:|---:|---:|---:|---:|---:|", *detail, "", "## Individual attempts", "",
              "| Combination | Run | Status | Original | Score | Change |", "|---|---:|---|---:|---:|---:|", *runs]
    return "\n".join(lines) + "\n"
