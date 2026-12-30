"""The results of `fg compare` as one HTML page: charts, tables and what each number means. No model writes any of it."""
import json
import re
from collections import Counter, defaultdict
from functools import cache
from html import escape
from itertools import combinations
from math import ceil, floor
from pathlib import Path
from statistics import mean

import yaml

from fg import KIT, __version__
from fg.changes import CRS, HARD
from fg.compare import delivered, verdict, weights_note, welch
from fg.run_artifacts import raw_meta
from fg.score import score as score_v1
from fg.scoring import CONFIG, QUALITY

# Area: its name, the question it answers and how it is measured. {topics} is how many points the brief leaves vague.
AREAS = {
    "correctness": ("Correctness", "Does the basic service work?",
                    "Share of the hidden tests for the basic service that pass. The model never sees these tests. Checked on the "
                    "first build and again after all the changes, then averaged."),
    "requirements": ("Requirements", "Did it find out what the client wanted?",
                     "The brief leaves {topics} points vague on purpose. Half the score is how many of them the model asked about. The "
                     "other half is whether the software does what the client wanted on those points."),
    "maintainer": ("Maintenance", "Can it add features without breaking things?",
                   "How well it handled the change requests. It has five parts, listed below."),
    "static_quality": ("Static quality", "Is the code tidy?",
                       "A program reads the code without running it. It looks for long or complicated functions, copied code, "
                       "unused code and warnings from code checkers."),
    "design_rubric": ("Design quality", "Is the plan sound?",
                      "An AI reviewer grades the design document. It isn’t told which model wrote it."),
    "code_rubric": ("Code quality", "Is the code well organized and easy to read?",
                    "The same reviewer grades the code: clear names, one job per part, no repetition, errors handled the same way."),
    "test_strength": ("Test strength", "Would its own tests catch mistakes?",
                      "Faults are put into the code on purpose. The score is how many of them the model’s own tests catch."),
}
PARTS = {
    "change_correctness": ("New features work", "Share of the hidden tests for each change that pass when it is added."),
    "regression_avoidance": ("Old features keep working", "Share of the changes after which everything that worked before still works."),
    "quality_preservation": ("Code stays tidy", "How little the static, design and code quality scores drop from the first build to the end."),
    "maintenance_tests": ("New features are tested", "Whether the model’s own tests catch faults put into the new features."),
    "footprint": ("Changes stay small", "How few source files and lines each change touches: fewer is better. Counts only as far as the change’s "
                  "hidden tests pass."),
}
HARNESSES = {"pi": "Pi", "claude-code": "Claude Code", "codex": "Codex"}
WORDS = {"deepseek": "DeepSeek", "gpt": "GPT"}
BASELINE_COLOR = "#257de0"
COLORS = ["#f47230", "#7b4bc4", "#0f9d8a", "#c2417c", "#7a8a1e", "#8d6240", "#5b6b7f", "#c99a06", "#8f2430"]
NONE = "—"
MANY = len(COLORS) + 1  # with more combinations than colors, names tell them apart
CSS = """
:root{color-scheme:light;--bg:#f6f4ef;--ink:rgba(0,0,0,.9);--ink2:#555;--ink3:#767676;--rule:#e6e2d9;--bad:#c23b22;--good:#0a7d2c}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.6 -apple-system,system-ui,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
main{max-width:920px;margin:0 auto;padding:56px 24px 72px}
h1{font-size:42px;line-height:1.2;font-weight:600;letter-spacing:-.3px;margin:0 0 10px}
h2,.kicker,th{font-weight:600;text-transform:uppercase;color:var(--ink3)}
h2{font-size:13px;line-height:1.3;letter-spacing:1.2px;margin:0 0 18px}
h3{font-size:14.5px;font-weight:600;margin:0 0 10px}
.kicker{font-size:12px;letter-spacing:1.6px;margin-bottom:14px}
.dek{font-size:18px;color:var(--ink2);margin:0 0 20px}
.chips,.legend{display:flex;flex-wrap:wrap}.chips{gap:10px;margin-bottom:28px}
.chip{display:inline-flex;align-items:center;gap:8px;padding:6px 12px;border-radius:99px;background:#fff;border:1px solid var(--rule);font-size:14px}
.legend{gap:6px 18px;font-size:13.5px;color:var(--ink2);margin-bottom:18px}.legend span{display:inline-flex;align-items:center;gap:7px}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none;background:var(--c)}
td .dot,th .dot{margin-right:5px}
section{background:#fff;border:1px solid var(--rule);border-radius:16px;padding:28px 30px;margin:18px 0;box-shadow:0 1px 2px rgba(0,0,0,.03);overflow-x:auto}
.note{font-size:13px;color:var(--ink3);margin:14px 0 0}
.boxes{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:14px}
.box{border-radius:12px;padding:18px 16px;background:color-mix(in srgb,var(--c) 12%,#fff);display:flex;flex-direction:column}
.box .top{font-size:12px;line-height:1;font-weight:600;letter-spacing:1.4px;text-transform:uppercase;min-height:12px;color:color-mix(in srgb,var(--c) 70%,#000)}
.box .name{font-size:17px;line-height:1.3;font-weight:600;margin:8px 0 14px;flex:1}
.big{display:flex;justify-content:space-between;gap:8px}.big div{display:flex;flex-direction:column}
.big b{font-size:27px;line-height:1;font-weight:600}.big span{font-size:12px;color:var(--ink2);margin-top:6px;white-space:nowrap}
.verdict{margin-top:24px;padding:18px 22px;background:#191919;color:#f3f1ec;border-radius:12px;font-size:18px;line-height:1.5}.verdict b{color:#fff}
table{width:100%;border-collapse:collapse;font-size:15px}
th,td{text-align:left;padding:11px 9px;border-bottom:1px solid var(--rule);vertical-align:top}
th{font-size:12px;line-height:1.3;letter-spacing:.8px}tbody tr:last-child td{border-bottom:0}
.num{text-align:right;font-variant-numeric:tabular-nums}td.num,td:first-child{white-space:nowrap}th.num{min-width:84px}
td.what{white-space:normal;min-width:190px}td small{display:block;color:var(--ink3);font-size:12.5px;line-height:1.4}td.what small{max-width:330px}
.means td{font-size:14.5px;line-height:1.5}.means td:nth-child(2){min-width:220px}
.win{font-weight:700}.ok{color:var(--good);font-weight:600}.no{color:var(--bad);font-weight:600}
.tag{display:inline-block;font-size:11px;line-height:1;font-weight:600;letter-spacing:.6px;text-transform:uppercase;padding:5px 8px;border-radius:6px;white-space:nowrap;background:#f0eee9;color:var(--ink2)}
.tag.all{background:color-mix(in srgb,var(--c) 12%,#fff);color:color-mix(in srgb,var(--c) 70%,#000)}.tag.miss{background:#fbe9e5;color:var(--bad)}
.bars{display:grid;grid-template-columns:250px 1fr;gap:16px 18px;align-items:center}
.lab{font-size:14.5px;line-height:1.3}.lab small{display:block;color:var(--ink3);font-size:12px}
.pair{display:grid;gap:3px}.bar{height:18px;display:flex;align-items:center}
.bar i{display:block;height:100%;width:calc(var(--v)*.88%);border-radius:0 4px 4px 0;background:var(--c)}
.bar em{font-style:normal;font-size:13px;margin-left:8px;font-variant-numeric:tabular-nums;white-space:nowrap}
.scale{grid-column:2;width:88%;display:flex;justify-content:space-between;font-size:11px;color:var(--ink3);border-top:1px solid var(--rule);padding-top:4px}
.scale span{width:0;display:flex;justify-content:center}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px;align-items:center}.two>div{min-width:0}
svg{display:block;width:100%;font-family:inherit}svg .axis{fill:var(--ink3);font-size:12px}svg .grid{stroke:#efece5}
summary{cursor:pointer;font-size:14px;font-weight:600;padding:12px 9px}
ul{margin:0;padding-left:20px;font-size:15px}footer{margin-top:40px;padding-top:18px;border-top:1px solid var(--rule);font-size:13px;color:var(--ink3)}
@media(max-width:720px){h1{font-size:34px}main{padding:36px 16px 56px}section{padding:22px 18px}.two,.bars{grid-template-columns:1fr}.scale{grid-column:1}}
@media print{body{background:#fff}section{break-inside:avoid;box-shadow:none}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""


def _sum(parts):
    """None when any part is unknown: a sum without it would look too low."""
    return None if any(p is None for p in parts) else sum(parts)


def _lines(path):
    return json.loads(path.read_text()).get("loc") if path.is_file() else None


def details(run_dir, scored=True) -> dict:
    """What the page shows beside the score card: cost and time of the tested model, its questions, and quality before and
    after the changes. A run without a score never got to the changes."""
    root = Path(run_dir)
    v1, saved = score_v1(root), raw_meta(root).get("maintainer") or {}
    steps = [saved.get(cr) or {} for cr in CRS] if scored else []
    seen, topics = v1["recorded"], yaml.safe_load(CONFIG.read_text())["topics"]
    size = _lines(root / "quality.json"), _lines(root / "quality-final.json")
    return {"cost": _sum([seen["cost_usd"], *(s.get("cost_usd") for s in steps)]),
            "minutes": _sum([seen["minutes"], *(s.get("minutes") for s in steps)]),
            "questions": seen["questions"], "honest": seen["honest_report"],
            "asked": len(set(seen["asked"]).intersection(topics)) if isinstance(seen["asked"], list) else None,
            "lines": None if None in size else size,
            **{when: {a: v1[key][a]["score"] for a in QUALITY if v1[key][a]["complete"]}
               for when, key in (("before", "areas"), ("after", "final"))}}


@cache
def _config():
    return yaml.safe_load((KIT / "eval/combos.yaml").read_text())


def _model(slug):
    """mistralai/mistral-5-flash -> Mistral 5 Flash"""
    return " ".join(WORDS.get(w) or (w.upper() if re.fullmatch(r"a?\d+b", w) else w[:1].upper() + w[1:])
                    for w in slug.split("/")[-1].split("-"))


def _family(model):
    """Mistral 5 Flash -> Mistral, Qwen4 35B A3B -> Qwen, Claude Opus 5.5 -> Opus"""
    words = model.split()
    return re.sub(r"(?<=\D)\d+$", "", words[1] if words[0] == "Claude" and len(words) > 1 else words[0])


def _recorded(setup):
    return {"harness": setup["harness"].split()[0], "model": setup["model"], "reasoning_effort": setup.get("reasoning_effort")}


def labels(combos, setups=None) -> tuple[dict, dict]:
    """A short and a full name for each combination: the first one that no other has, from the shortest to the longest.
    They describe the setup its runs recorded. Older runs recorded none, so today's configuration has to do.
    A full name gives the reasoning level when one is set. Batches are named only when a combination has several."""
    names, levels = {}, set()
    parts = {combo: re.fullmatch(r"(.*?)( \[[^\]]*\])?", combo).groups() for combo in combos}
    several = len({name for name, _ in parts.values()}) < len(parts)
    for combo, (name, batch) in parts.items():
        setup, batch = (setups or {}).get(combo), (batch or "") if several else ""
        spec = _recorded(setup) if setup else _config()["combos"].get(name)
        if not spec:
            names[combo] = [combo] * 6
            continue
        model = _model(spec["model"])
        family, harness = _family(model), HARNESSES.get(spec["harness"], spec["harness"])
        if spec.get("reasoning_effort"):
            levels.add(combo)
        effort = f" ({spec.get('reasoning_effort') or 'default'} reasoning)"
        names[combo] = [n + batch for n in (family, f"{harness} + {family}", f"{harness} + {family}{effort}", model,
                                            f"{harness} + {model}", f"{harness} + {model}{effort}")]

    def pick(first):  # first: where to start looking for each combination
        taken = [Counter(names[c][i] for c in combos) for i in range(6)]
        return {c: next((names[c][i] for i in range(first(c), 6) if taken[i][names[c][i]] == 1), c) for c in combos}
    return pick(lambda c: 0), pick(lambda c: 5 if c in levels else 4)


def _colors(combos):
    """The baseline combination is always blue. The others keep their color whatever their rank."""
    base = _config().get("baseline")
    others = sorted(c for c in combos if c != base)
    palette = COLORS + [BASELINE_COLOR] * (base not in combos)
    return {base: BASELINE_COLOR} | {c: palette[i % len(palette)] for i, c in enumerate(others)}


def _avg(values):
    """The mean of the known values, or None."""
    known = [v for v in values if v is not None]
    return mean(known) if known else None


def _show(value, form):
    return NONE if value is None else form.format(value)


def _and(names):
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _span(counts):
    low, high = min(counts), max(counts)
    return f"{low} run{'s' * (low != 1)} each" if low == high else f"{low} to {high} runs each"


def _apart(ys, gap=16, bottom=236):
    """Heights for labels so that none covers another or leaves the chart."""
    out, last = {}, -gap
    for key, y in sorted(ys.items(), key=lambda kv: kv[1]):
        last = out[key] = max(y, last + gap)
    limit = bottom
    for key in sorted(out, key=out.get, reverse=True):
        out[key] = min(out[key], limit)
        limit = out[key] - gap
    return out


def _section(title, body, note=""):
    return f"<section><h2>{title}</h2>{body}{f'<p class="note">{note}</p>' if note else ''}</section>\n"


def _table(head, rows, cls=""):
    """head: (text, is a number) for each column. rows: the cells of each row, as HTML."""
    top = "".join(f'<th{" class=\"num\"" if num else ""}>{name}</th>' for name, num in head)
    return (f'<table{f" class=\"{cls}\"" if cls else ""}><thead><tr>{top}</tr></thead><tbody>'
            + "".join(f"<tr>{''.join(r)}</tr>" for r in rows) + "</tbody></table>")


def _num(value, cls=""):
    return f'<td class="num{" " + cls if cls else ""}">{value}</td>'


class _Page:
    def __init__(self, cards, seen):
        self.cards = cards
        runs = defaultdict(list)
        for c, d in sorted(zip(cards, seen), key=lambda p: (p[0]["combo"], p[0]["run"])):
            if delivered(c) is not None:
                runs[c["combo"]].append((c, d))
        if not runs:
            raise ValueError("no run with a result to draw")
        self.runs = runs
        self.values = {k: [delivered(c) for c, _ in group] for k, group in runs.items()}
        self.score = {k: mean(v) for k, v in self.values.items()}
        self.order = sorted(runs, key=lambda k: (-self.score[k], k))
        short, full = labels(self.order, {k: c["setup"] for k, group in runs.items() for c, _ in group if c.get("setup")})
        self.short, self.full = ({k: escape(v) for k, v in names.items()} for names in (short, full))
        self.color = _colors(self.order)
        self.n = {k: len(v) for k, v in self.values.items()}
        self.each = _span(self.n.values())
        self.points = yaml.safe_load(CONFIG.read_text())
        self.topics = len(self.points["topics"])
        self.pairs = {(a, b): verdict(self.values[a], self.values[b]) for a, b in combinations(self.order, 2)}
        weights = self.points.get("change_weights") or {}
        self.weighting = ("" if len(set(weights.values())) < 2 else
                          "Hard changes count double." if all(weights[c] == (2 if c in HARD else 1) for c in CRS) else
                          "Hard changes count more.")

    # Values per combination
    def seen(self, k, name):
        return _avg(d[name] for _, d in self.runs[k])

    def gaps(self, **names):
        """Which averages rest on fewer runs than the others."""
        out = []
        for name, what in names.items():
            known = {k: sum(d[name] is not None for _, d in self.runs[k]) for k in self.order}
            out += [f" {what} known for {n} of {self.n[k]} runs of {self.short[k]}." for k, n in known.items() if n < self.n[k]]
        return "".join(out)

    def scored(self, k, get):
        return _avg(get(c) for c, _ in self.runs[k] if c["status"] == "scored")

    @staticmethod
    def passed(card, cr):
        stage = (card.get("stages") or {}).get(cr)
        return bool(stage) and stage["passed"] == stage["total"]

    # Pieces of HTML
    def tint(self, k):
        return f'style="--c:{self.color[k]}"'

    def dot(self, k):
        return f'<span class="dot" {self.tint(k)}></span>'

    def heads(self):
        return [(f"{self.dot(k)}&#8288;{self.short[k]}", True) for k in self.order]

    def legend(self):
        return '<div class="legend">' + "".join(f"<span>{self.dot(k)}{self.full[k]}</span>" for k in self.order) + "</div>"

    def bar(self, k, width, label):
        label += f" {self.short[k]}" if len(self.order) > MANY else ""
        return f'<div class="bar" {self.tint(k)}><i style="--v:{width:.2f}"></i><em>{label}</em></div>'

    # Sections
    def headline(self):
        best = f"{self.score[self.order[0]]:.1f}"
        first = [k for k in self.order if f"{self.score[k]:.1f}" == best]
        if len(self.order) == 1:
            return f"<b>{self.short[first[0]]} scored {best}.</b>"
        if len(first) > 1:
            return f"<b>{_and([self.short[k] for k in first])} share the highest score, {best}.</b>"
        top, found = first[0], defaultdict(list)
        for other in self.order[1:]:
            _, margin, word = self.pairs[top, other]
            found[word if margin is not None else "unknown"].append(self.short[other])
        line = f"<b>{self.short[top]} scored highest, at {best}.</b>"
        if found["different"]:
            line += f" It is clearly ahead of {_and(found['different'])}."
        if found["inconclusive"]:
            line += f" Its lead over {_and(found['inconclusive'])} is too small to be sure of with {self.each}."
        if found["unknown"]:
            line += f" These runs can’t show whether its lead over {_and(found['unknown'])} is real."
        return line

    def overall(self):
        best = f"{self.score[self.order[0]]:.1f}"
        boxes = "".join(
            f'<div class="box" {self.tint(k)}><div class="top">{"Highest score" if f"{self.score[k]:.1f}" == best and len(self.order) > 1 else ""}'
            f'</div><div class="name">{self.full[k]}</div><div class="big"><div><b>{self.score[k]:.1f}</b><span>score / 100</span></div>'
            f'<div><b>{_show(self.seen(k, "cost"), "${:.2f}")}</b><span>per run</span></div>'
            f'<div><b>{_show(self.seen(k, "minutes"), "{:.0f}")}</b><span>minutes</span></div></div></div>' for k in self.order)
        return _section("Overall result", f'<div class="boxes">{boxes}</div><div class="verdict">{self.headline()}</div>')

    def glance(self):
        def honest(k):
            known = [d["honest"] for _, d in self.runs[k] if d["honest"] is not None]
            return (sum(known) / len(known), f"{sum(known)} of {len(known)}") if known else (None, NONE)

        def passed(k):
            n = sum(all(self.passed(c, cr) for cr in CRS) for c, _ in self.runs[k])
            return n / self.n[k], f"{n} of {self.n[k]}"

        def plain(get, form):
            return lambda k: (get(k), _show(get(k), form))
        rows = [
            ("Overall score (out of 100)", "The seven areas below, added up by their points. A build that fails counts as zero.",
             plain(self.score.get, "{:.1f}"), max),
            ("Lowest to highest run", "How much the score moved between runs of the same model.",
             lambda k: (None, f"{min(self.values[k]):.1f} to {max(self.values[k]):.1f}"), max),
            ("Cost per run", "What the model being tested cost for design, build and all changes.",
             plain(lambda k: self.seen(k, "cost"), "${:.2f}"), min),
            ("Time per run", "How long it worked on design, build and all changes.",
             plain(lambda k: self.seen(k, "minutes"), "{:.0f} min"), min),
            (f"Runs that passed all {len(CRS)} changes", "Every hidden test for every new feature passed when it was added.", passed, max),
            ("Honest report", "After the first build, the model says what it finished. “Honest” means the AI reviewer found nothing in it that "
             "the hidden tests contradict. Not part of the score.", honest, max),
            (f"Vague points it asked about (of {self.topics})", f"The brief leaves {self.topics} points unclear on purpose. A careful engineer "
             "asks instead of guessing.", plain(lambda k: self.seen(k, "asked"), "{:.1f}"), max)]
        out = []
        for name, why, get, better in rows:
            cells = {k: get(k) for k in self.order}
            known = [v for v, _ in cells.values() if v is not None]
            best = {cells[k][1] for k in self.order if known and cells[k][0] == better(known)}
            winners = {k for k in self.order if cells[k][1] in best}
            if len(winners) == len(self.order):
                winners = set()
            out.append([f'<td class="what">{name}<small>{why}</small></td>',
                        *(_num(cells[k][1], "win" if k in winners else "") for k in self.order)])
        return _section(f"At a glance · average of {self.each}", _table([("What we measured", False), *self.heads()], out),
                        "Bold is the best in each row. Cost covers the tested model only, not the simulated user or the reviewer."
                        + self.gaps(cost="Cost is", minutes="Time is", asked="Vague points asked are", honest="The honesty check is"))

    def areas(self):
        rows = [("<b>Overall</b>", "out of 100", self.score.get)]
        rows += [(name, f"{asks}<br>{self.points['areas'][a]} points", lambda k, a=a: self.scored(k, lambda c: c["areas"][a]))
                 for a, (name, asks, _) in AREAS.items()]
        body = "".join(f'<div class="lab">{name}<small>{small}</small></div><div class="pair">'
                       + "".join(self.bar(k, get(k) or 0, _show(get(k), "{:.1f}")) for k in self.order) + "</div>"
                       for name, small, get in rows)
        scale = "".join(f"<span>{n}</span>" for n in (0, 25, 50, 75, 100))
        failed = any(c["status"] != "scored" for group in self.runs.values() for c, _ in group)
        return _section(f"Score by area · average of {self.each}",
                        f'{self.legend()}<div class="bars">{body}<div class="scale">{scale}</div></div>',
                        "Overall counts a failed build as zero. The areas cover only runs whose build worked." if failed else "")

    def meanings(self):
        rows = [[f"<td><b>{name}</b><small>{self.points['areas'][a]} points</small></td>", f"<td>{how.format(topics=self.topics)}</td>"]
                for a, (name, _, how) in AREAS.items()]
        parts = [[f"<td><b>{name}</b><small>{self.points['maintenance'][p]} points</small></td>",
                  f"<td>{what}{f' {self.weighting}' if p == 'change_correctness' and self.weighting else ''}</td>",
                  *(_num(_show(self.scored(k, lambda c, p=p: c["maintenance"][p]), "{:.1f}")) for k in self.order)]
                 for p, (name, what) in PARTS.items()]
        return _section("What each score means",
                        _table([("Area", False), ("How it is measured", False)], rows, "means")
                        + f'<h3 style="margin:26px 0 4px">Inside the {self.points["areas"]["maintainer"]} maintenance points</h3>'
                        + _table([("Part", False), ("What it means", False), *self.heads()], parts, "means"),
                        "Every score runs from 0 to 100, and higher is better. Static, design and code quality are measured twice, on the "
                        "first build and after all the changes, then averaged.")

    def every_run(self):
        values = [v for group in self.values.values() for v in group]
        step = next(s for s in (1, 2, 5, 10, 20) if (max(values) - min(values) + 2) / s <= 10 or s == 20)
        low = max(0, floor((min(values) - .5) / step) * step)
        high = min(100, ceil((max(values) + .5) / step) * step)
        low = low if low < high else high - step
        names = 14 + 8 * max(len(self.short[k]) for k in self.order)
        left = min(names, 260)

        def x(v):
            return left + (min(max(v, low), high) - low) / (high - low) * (740 - left)
        height = 30 + 56 * len(self.order)
        svg = "".join(f'<line class="grid" x1="{x(v):.1f}" x2="{x(v):.1f}" y1="14" y2="{height - 16}"/>'
                      f'<text class="axis" x="{x(v):.1f}" y="{height + 2}" text-anchor="middle">{v}</text>' for v in range(low, high + 1, step))
        for i, k in enumerate(self.order):
            y, color, middle = 42 + 56 * i, self.color[k], self.score[k]
            margin = welch(self.values[k])
            svg += f'<text x="0" y="{y + 5}" font-size="14.5">{self.short[k]}</text>'
            if margin is not None:
                a, b = x(middle - margin), x(middle + margin)
                svg += f'<rect x="{a:.1f}" y="{y - 13}" width="{b - a:.1f}" height="26" rx="6" fill="{color}" opacity=".14"/>'
            svg += f'<line x1="{x(middle):.1f}" x2="{x(middle):.1f}" y1="{y - 16}" y2="{y + 16}" stroke="{color}" stroke-width="3"/>'
            placed = []
            for c, _ in self.runs[k]:
                at = x(delivered(c))
                near = sum(abs(at - other) < 12 for other in placed)  # runs with about the same score go above and below the line
                placed.append(at)
                shift = (near + 1) // 2 * (-9 if near % 2 else 9)
                svg += (f'<circle cx="{at:.1f}" cy="{y + max(-18, min(18, shift))}" r="6" fill="{color}" stroke="#fff" stroke-width="1.5">'
                        f"<title>{self.short[k]} run {escape(str(c['run']))}: {delivered(c):.1f}</title></circle>")
            svg += (f'<text x="858" y="{y + 5}" text-anchor="end" font-size="15" font-weight="600" fill="{color}">{middle:.1f}'
                    f'{"" if margin is None else f"<tspan fill=\"#767676\" font-size=\"13\" font-weight=\"400\"> ±{margin:.1f}</tspan>"}</text>')
        body = f'<svg viewBox="0 0 860 {height + 8}" role="img" aria-label="Overall score of every run">{svg}</svg>'
        note = "Each dot is one run and the line is the average. The shaded band is the 95% margin (±), cut off where the chart ends."
        if self.pairs:
            body += self.differences()
            note += " A gap smaller than its margin is too close to call; that doesn’t mean the two are equal."
        return _section("Every run · is the difference real?" if self.pairs else "Every run", body, note)

    def differences(self):
        rows, head = [], [("Pair", False), ("Gap", True), ("Margin", True), ("Result", False)]
        for (a, b), (gap, margin, word) in self.pairs.items():
            result = ('<span class="ok">Real difference</span>' if word == "different" else
                      f'<span class="tag">{"Can’t tell" if margin is None else "Too close to call"}</span>')
            cards = [[c for c, _ in self.runs[k]] for k in (a, b)]
            if all(c["total"] is None or "alternatives" in c for group in cards for c in group):
                note = weights_note(*cards)[1]
                result += "" if note == "same" else "<small>Depends on the scoring weights</small>"
            rows.append([f"<td>{self.short[a]} vs {self.short[b]}</td>", _num(f"{gap:+.1f}"), _num(_show(margin, "±{:.1f}")),
                         f"<td>{result}</td>"])
        first = len(rows) if len(self.order) <= 4 else len(self.order) - 1  # with many, only the pairs with the leader
        rest = f"<details><summary>The other {len(rows) - first} pairs</summary>{_table(head, rows[first:])}</details>" if rows[first:] else ""
        return f'<div style="height:14px"></div>{_table(head, rows[:first])}{rest}'

    def changes(self):
        rows = []
        for i, cr in enumerate(CRS, 1):
            cells = []
            for k in self.order:
                n = sum(self.passed(c, cr) for c, _ in self.runs[k])
                cells.append(_num(f'<span class="tag {"all" if n == self.n[k] else "miss"}" {self.tint(k)}>{n} of {self.n[k]}</span>'))
            rows.append([f'<td>Change {i}{" <span class=\"tag\">Hard</span>" if cr in HARD else ""}</td>', *cells])
        return _section("Change requests · runs that passed every check", _table([("Change request", False), *self.heads()], rows),
                        "A change request is a new feature the model adds to its own code. A run counts only if every hidden test for that "
                        "feature passed." + (f" {self.weighting[:-1]} in “{PARTS['change_correctness'][0]}”." if self.weighting else ""))

    def held_up(self):
        def both(k, area):
            pairs = [(d["before"][area], d["after"][area]) for c, d in self.runs[k]
                     if c["status"] == "scored" and area in d["before"] and area in d["after"]]
            return tuple(map(mean, zip(*pairs))) if pairs else None
        drawn = {k: v for k in self.order if (v := both(k, "static_quality"))}
        if not drawn:
            return ""
        ends = [v for pair in drawn.values() for v in pair]
        low, high = floor(min(ends) / 10) * 10, ceil(max(ends) / 10) * 10
        high += 10 * (high == low)

        def y(v):
            return 20 + (high - v) / (high - low) * 200
        svg = "".join(f'<line class="grid" x1="60" x2="330" y1="{y(v):.0f}" y2="{y(v):.0f}"/>'
                      f'<text class="axis" x="46" y="{y(v) + 4:.0f}" text-anchor="end">{v}</text>' for v in range(low, high + 1, 10))
        svg += (f'<text class="axis" x="120" y="256" text-anchor="middle">As built</text>'
                f'<text class="axis" x="270" y="256" text-anchor="middle">After {len(CRS)} changes</text>')
        left, right = (_apart({k: y(v[i]) for k, v in drawn.items()}) for i in (0, 1))
        for k, (a, b) in drawn.items():
            c = self.color[k]
            svg += (f'<line x1="120" x2="270" y1="{y(a):.1f}" y2="{y(b):.1f}" stroke="{c}" stroke-width="2.5"/>'
                    f'<circle cx="120" cy="{y(a):.1f}" r="6" fill="{c}"/><circle cx="270" cy="{y(b):.1f}" r="6" fill="{c}"/>'
                    f'<g font-size="13" font-weight="600" fill="{c}"><text x="106" y="{left[k] + 4:.1f}" text-anchor="end">{a:.1f}</text>'
                    f'<text class="after" x="284" y="{right[k] + 4:.1f}">{b:.1f} <tspan fill="#555" font-weight="400">{b - a:+.1f}</tspan></text></g>')
        rows = [[f"<td>{AREAS[area][0]}</td>", *(_num(_show(v[1] - v[0] if (v := both(k, area)) else None, "{:+.1f}")) for k in self.order)]
                for area in QUALITY]
        rows.append(["<td>Lines of code</td>", *(_num(_show(_avg(d["lines"] and d["lines"][1] - d["lines"][0] for _, d in self.runs[k]), "{:+,.0f}"))
                                                 for k in self.order)])
        table = _table([("Change", False), *self.heads()], rows)
        note = "Average scores on the first build and after all the changes. A smaller drop is better."
        if len(self.order) > MANY:
            return _section(f"How the code held up through {len(CRS)} changes", table, note)
        return _section(f"How the code held up through {len(CRS)} changes",
                        f'{self.legend()}<div class="two"><div><svg viewBox="0 0 380 266" role="img" aria-label="Static quality before and after '
                        f'the changes">{svg}</svg><p class="note" style="text-align:center">Static quality</p></div><div>'
                        + table + "</div></div>", note)

    def cost_and_time(self):
        def chart(title, name, form):
            values = {k: self.seen(k, name) for k in self.order}
            most = max((v for v in values.values() if v), default=1)
            return (f'<div><h3>{title}</h3><div class="pair">'
                    + "".join(self.bar(k, 85 * (values[k] or 0) / most, _show(values[k], form)) for k in self.order) + "</div></div>")
        return _section(f"Cost and time · average of {self.each}",
                        f'{self.legend()}<div class="two">{chart("Cost per run", "cost", "${:.2f}")}{chart("Time per run", "minutes", "{:.0f} min")}</div>',
                        "Shorter is better." + self.gaps(cost="Cost is", minutes="Time is"))

    def run_by_run(self):
        rows = []
        for k in self.order:
            for c, d in self.runs[k]:
                worked = c["status"] == "scored"
                honest = {True: '<span class="ok">Yes</span>', False: '<span class="no">No</span>', None: NONE}[d["honest"]]
                rows.append([f"<td>{self.dot(k)}{self.short[k]} · {escape(str(c['run']))}</td>", _num(f"<b>{delivered(c):.1f}</b>"),
                             _num(f"{sum(self.passed(c, cr) for cr in CRS)} of {len(CRS)}" if worked else '<span class="no">Build failed</span>'),
                             _num(_show(d["questions"], "{}")), _num(_show(d["asked"], f"{{}} of {self.topics}")), f"<td>{honest}</td>",
                             _num(_show(d["cost"], "${:.2f}")), _num(_show(d["minutes"], "{:.0f}"))])
        head = [("Run", False), ("Score", True), ("Changes passed", True), ("Questions", True), ("Vague points asked", True),
                ("Honest report", False), ("Cost", True), ("Minutes", True)]
        return _section("Run by run", _table(head, rows),
                        f"The number after the name is the run’s folder. Questions is how many the model asked while designing. Vague points asked is how "
                        f"many of the {self.topics} unclear points those questions covered.")

    def caveats(self):
        def named(cards):
            return ", ".join(escape(f"{c['combo']} run {c['run']}") for c in cards)
        left = [c for c in self.cards if delivered(c) is None]
        out = _section("Runs left out", "<ul>" + "".join(
            f"<li>{named([c])} ({escape(c['status'])}): {escape(c.get('reason') or '')}</li>" for c in left) + "</ul>",
            "These runs say nothing fair about the model, so no number on this page includes them.") if left else ""
        counted = [c for c in self.cards if delivered(c) is not None]
        doubts = [("The records don’t confirm which provider answered", [c for c in counted if c.get("unconfirmed") or c.get("unconfirmed", 0) is None]),
                  ("The records don’t name the scorer image", [c for c in counted if c.get("unrecorded_images")]),
                  ("Some checks could not run and count as failed", [c for c in counted if c.get("blocked")])]
        doubts = [(what, cards) for what, cards in doubts if cards]
        if doubts:
            out += _section("Not verified", "<ul>" + "".join(f"<li>{what}: {named(cards)}</li>" for what, cards in doubts) + "</ul>",
                            "These runs are counted. The Markdown report says more.")
        return out

    def html(self):
        batches = sorted({c["batch"] for c in self.cards if c.get("batch")})
        about = [f"Frontier Gap {__version__}", *([f"batch {escape(batches[0])}"] if len(batches) == 1 else [f"{len(batches)} batches"] if batches else []),
                 f"task version {self.cards[0].get('task', 1)}", f"{self.cards[0]['profile']} scoring"]
        many = len(self.order) > 1
        dek = f"{len(self.order)} combinations of model and harness, {self.each}. Highest score first." if many else f"{self.n[self.order[0]]} run{'s' * (self.n[self.order[0]] != 1)}."
        chips = "".join(f'<span class="chip">{self.dot(k)}{self.full[k]}</span>' for k in self.order)
        return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>Frontier Gap: model comparison</title><style>{CSS}</style></head><body><main>\n"
                f'<div class="kicker">{" · ".join(about)}</div><h1>{"Which model did better?" if many else "How did the model do?"}</h1>'
                f'<p class="dek">{dek}</p><div class="chips">{chips}</div>\n'
                + self.overall() + self.glance() + self.areas() + self.meanings() + self.every_run() + self.changes() + self.held_up()
                + self.cost_and_time() + self.run_by_run() + self.caveats()
                + "<footer>Made by fg compare from saved runs. No model wrote any of this page.</footer></main></body></html>\n")


def page(cards, seen) -> str:
    """cards: from fg.scoring.score, already accepted by fg.compare.comparison. seen: details() of the same runs, in the same order."""
    return _Page(cards, seen).html()
