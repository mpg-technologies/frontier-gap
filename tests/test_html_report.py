"""The HTML page of `fg compare`: the same results as the Markdown report, drawn."""
import json
import re
import shutil
from html.parser import HTMLParser

import pytest
import yaml

from fg.changes import CRS, HARD
from fg.cli import main
from fg.html_report import AREAS, PARTS, details, labels, page
from fg.scoring import CONFIG
from test_scoring import _evidence, run  # noqa: F401  (a fixture)

POINTS = yaml.safe_load(CONFIG.read_text())


def card(combo, n, total, status="scored", **more):
    scored = status == "scored"
    base = {"profile": "expanded", "task": 2, "combo": combo, "run": n, "v1": total, "total": total, "status": status,
            "batch": "b", "unconfirmed": [], "unrecorded_images": []}
    if scored:
        base |= {"areas": dict.fromkeys(AREAS, 80.0), "maintenance": dict.fromkeys(PARTS, 70.0),
                 "stages": {cr: {"passed": 4, "total": 4} for cr in CRS}}
    return base | more


def detail(**more):
    return {"cost": .2, "minutes": 20.0, "questions": 9, "asked": 3, "honest": True, "lines": (700, 1200),
            "before": dict.fromkeys(("static_quality", "code_rubric", "design_rubric"), 80.0),
            "after": dict.fromkeys(("static_quality", "code_rubric", "design_rubric"), 60.0)} | more


def text(html):
    """What a reader sees, on one line."""
    html = re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class Balanced(HTMLParser):
    VOID = {"meta", "br"}

    def __init__(self):
        super().__init__()
        self.open = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass  # closes itself

    def handle_endtag(self, tag):
        assert self.open and self.open.pop() == tag, tag


def check(html):
    parser = Balanced()
    parser.feed(html)
    assert parser.open == []
    assert not re.search(r"https?://|<script|\bnan\b|None", html)
    return text(html)


def build(scores, **more):
    cards = [card(c, n, v) for c, values in scores.items() for n, v in enumerate(values, 1)]
    return page(cards, [detail(**more) for _ in cards])


def test_the_best_model_comes_first_and_a_real_lead_is_told_from_chance():
    out = check(build({"pi-deepseek-1214": [80.0, 80.2, 80.1], "pi-mistral-5-flash": [90.0, 90.2, 90.1],
                       "claude-opus": [89.0, 91.0, 90.0]}))
    assert "Mistral scored highest, at 90.1." in out
    assert "clearly ahead of DeepSeek." in out
    assert "lead over Opus is too small to be sure of with 3 runs each" in out
    assert out.index("90.1") < out.index("90.0") < out.index("80.1")
    assert out.count("Real difference") == 2 and out.count("Too close to call") == 1


def test_every_metric_is_explained_with_the_points_in_use():
    out = check(build({"claude-opus": [90.0, 91.0]}))
    for name in ("Honest report", "Vague points it asked about", "Correctness", "Requirements", "Maintenance", "Static quality",
                 "Design quality", "Code quality", "Test strength", "Old features keep working"):
        assert name in out, name
    assert f"Correctness {POINTS['areas']['correctness']} points" in out
    assert f"Inside the {POINTS['areas']['maintainer']} maintenance points" in out
    assert f"Runs that passed all {len(CRS)} changes" in out
    assert ("count double" in out) == bool(HARD)


def test_a_failed_build_counts_as_zero_and_a_run_left_out_is_named():
    cards = [card("claude-opus", 1, 90.0), card("claude-opus", 2, None, "below gate"),
             card("claude-opus", 3, None, "invalid", reason="provider <b>wrong</b>")]
    html = page(cards, [detail(), detail(before={}, after={}, lines=None), detail()])
    out = check(html)
    assert "45.0" in out and "1 of 2" in out  # the mean of 90 and 0, and the changes it passed
    assert "Runs left out" in out and "&lt;b&gt;wrong" in html and "<b>wrong" not in html
    assert "Build failed" in out


def test_combinations_without_a_result_or_with_missing_records():
    cards = [card("claude-opus", 1, 90.0), card("pi-deepseek-1214", 1, None, "incomplete", reason="missing tests.json")]
    out = check(page(cards, [detail(cost=None, minutes=None, honest=None, asked=None, questions=None, lines=None), detail()]))
    assert "missing tests.json" in out and "—" in out
    with pytest.raises(ValueError, match="no run with a result"):
        page(cards[1:], [detail()])


def test_one_run_each_never_claims_a_difference():
    out = check(build({"claude-opus": [95.0], "pi-deepseek-1214": [60.0]}))
    assert "Real difference" not in out and "clearly ahead" not in out and "Can’t tell" in out


def test_equal_scores_share_the_first_place():
    out = check(build({"claude-opus": [90.0, 90.0], "pi-deepseek-1214": [90.0, 90.0]}))
    assert "share the highest score" in out and out.count("Highest score ") >= 2


def test_names_are_as_short_as_they_can_be():
    short, full = labels(["pi-mistral-5-flash", "pi-mistral-5-flash-high", "claude-opus", "claude-qwen4-35b-morph"])
    assert short["claude-opus"] == "Opus" and full["claude-opus"] == "Claude Code + Claude Opus 5.5 (high reasoning)"
    assert short["claude-qwen4-35b-morph"] == "Qwen"
    assert short["pi-mistral-5-flash-high"] == "Pi + Mistral (high reasoning)"
    assert full["pi-mistral-5-flash-high"] == "Pi + Mistral 5 Flash (high reasoning)"
    assert full["pi-mistral-5-flash"] == "Pi + Mistral 5 Flash (default reasoning)"
    short, _ = labels(["pi-mistral-5-flash", "claude-mistral-5-flash"])
    assert set(short.values()) == {"Pi + Mistral", "Claude Code + Mistral"}
    short, _ = labels(["pi-deepseek [a]", "pi-deepseek [b]", "pi-deepseek-1214 [a]"])
    assert short["pi-deepseek [b]"] == "DeepSeek [b]" and short["pi-deepseek-1214 [a]"] == "DeepSeek V4.1 Flash 1214 [a]"


def test_batches_are_named_only_when_a_combination_has_several():
    short, full = labels(["claude-opus-medium [a]", "pi-qwen4-35b-morph-high [b]"])
    assert list(short.values()) == ["Opus", "Qwen"]
    assert full["claude-opus-medium [a]"] == "Claude Code + Claude Opus 5.5 (medium reasoning)"
    assert not any("[" in name for name in full.values())
    short, _ = labels(["claude-opus [a]", "claude-opus [b]", "pi-mistral-5-flash [b]"])
    assert list(short.values()) == ["Opus [a]", "Opus [b]", "Mistral [b]"]


def test_only_the_pairs_with_the_leader_stay_open_when_there_are_many():
    combos = ["claude-opus", "pi-deepseek-1214", "pi-mistral-5-flash", "pi-qwen4-35b", "pi-inkling-small"]
    html = build({c: [80.0 + i, 81.0 + i] for i, c in enumerate(combos)})
    check(html)
    assert "The other 6 pairs" in html and html.count("<details>") == 1
    assert "<details>" not in build({c: [80.0 + i, 81.0 + i] for i, c in enumerate(combos[:4])})


def test_many_combinations_and_batches_stay_apart():
    combos = ["pi-mistral-5-flash", "pi-mistral-5-flash-high", "claude-mistral-5-flash", "gone-from-config",
              *(f"pi-mistral-5-flash [{b}]" for b in "abcdef")]
    assert len(set(labels(combos)[0].values())) == len(set(labels(combos)[1].values())) == len(combos)
    html = build({c: [80.0 + i, 81.0 + i] for i, c in enumerate(combos)})
    assert "gone-from-config" in check(html)
    ys = [float(y) for y in re.findall(r'class="after" x="[\d.]+" y="([\d.]+)"', html)]
    assert len(ys) == 10 and max(ys) <= 240 and all(b - a > 12 for a, b in zip(sorted(ys), sorted(ys)[1:]))


def test_more_combinations_than_colors_are_told_apart_by_name():
    combos = [f"combo-{i:02}" for i in range(17)]
    html = build({c: [80.0, 80.0] for c in combos})
    out = check(html)
    assert 'class="after"' not in html and "80.0 combo-16" in out  # no line chart, and every bar carries its name
    assert "-20.0" in out  # the change in static quality is still in the table


def test_every_run_can_be_seen_and_a_wide_margin_is_written_out():
    html = build({"claude-opus": [90.0] * 5, "pi-deepseek-1214": [80.0, 90.0]})
    check(html)
    spots = re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="6" fill="[^"]+" stroke', html)
    assert len(spots) == len(set(spots)) == 7
    assert "±63.6" in text(html)  # wider than the chart


def test_private_test_names_never_reach_the_page():
    c = card("claude-opus", 1, 90.0, blocked={CRS[-1]: ["test_secret_name"]}, unmeasured=["secret_fault"],
             unconfirmed=["build"])
    html = page([c], [detail()])
    assert "secret" not in html and "claude-opus" not in text(html).split("Not verified")[0]
    assert "Not verified" in check(html)


def test_details_count_every_step_of_the_run(run):  # noqa: F811
    meta = yaml.safe_load((run / "meta.yaml").read_text())
    meta |= {"cost_usd": .5, "minutes": 10, "asked": ["A1", "A3"], "questions": 7, "honest_report": False,
             "maintainer": {cr: {"cost_usd": .1, "minutes": 2} for cr in CRS}}
    (run / "meta.yaml").write_text(yaml.safe_dump(meta))
    d = details(run)
    assert d["cost"] == pytest.approx(.5 + .1 * len(CRS)) and d["minutes"] == 10 + 2 * len(CRS)
    assert (d["asked"], d["questions"], d["honest"]) == (2, 7, False)
    meta["maintainer"][CRS[0]]["cost_usd"] = None
    (run / "meta.yaml").write_text(yaml.safe_dump(meta))
    assert details(run)["cost"] is None  # a part is unknown, so the sum is
    del meta["maintainer"][CRS[0]]
    meta["maintainer"]["CR99"] = {"cost_usd": 5, "minutes": 50}
    meta["asked"] = ["A1", "A1", "elsewhere"]
    (run / "meta.yaml").write_text(yaml.safe_dump(meta))
    d = details(run)
    assert d["cost"] is None and d["minutes"] is None and d["asked"] == 1  # a change without a record is unknown too
    assert details(run, scored=False)["cost"] == .5  # a failed build never gets to the changes


def test_a_mean_of_fewer_runs_says_so():
    cards = [card("claude-opus", n, 90.0) for n in (1, 2, 3)]
    out = check(page(cards, [detail(), detail(cost=None), detail(cost=None, minutes=None)]))
    assert "Cost is known for 1 of 3 runs of Opus" in out and "Time is known for 2 of 3 runs of Opus" in out
    assert "is known for" not in check(page(cards, [detail()] * 3))


def test_names_come_from_what_the_runs_recorded():
    setup = {"harness": "codex 1.2", "model": "openai/gpt-9-mini", "reasoning_effort": "low"}
    short, full = labels(["claude-opus", "claude-opus [b]"], {"claude-opus": setup, "claude-opus [b]": setup})
    assert full["claude-opus"] == "Codex + GPT 9 Mini (low reasoning)" and short["claude-opus [b]"] == "GPT [b]"
    assert "Codex + GPT 9 Mini (low reasoning)" in check(page([card("claude-opus", 1, 90.0, setup=setup)], [detail()]))


def test_a_verdict_that_depends_on_the_weights_is_marked():
    def cards(combo, values, other):
        return [card(combo, n, v, alternatives={"new_equal": v, "old_equal": o}) for n, (v, o) in enumerate(zip(values, other), 1)]
    a, b = cards("claude-opus", [90.0, 90.2], [80.0, 80.2]), cards("pi-deepseek-1214", [80.0, 80.2], [80.1, 80.3])
    assert "Depends on the scoring weights" in check(page(a + b, [detail()] * 4))
    b = cards("pi-deepseek-1214", [80.0, 80.2], [70.0, 70.2])
    assert "Depends on" not in check(page(a + b, [detail()] * 4))


def test_compare_writes_the_page(run, tmp_path, capsys):  # noqa: F811
    _evidence(run)
    saved = tmp_path / "runs/x/1"
    shutil.copytree(run, saved)
    (saved / "state.json").write_text(json.dumps({"done": True}))
    args, out = ["compare", str(tmp_path / "runs")], tmp_path / "page.html"
    assert main([*args, "--html", str(out)]) == 0
    assert "What each score means" in check(out.read_text()) and "measured scoring" in out.read_text()
    capsys.readouterr()
    assert main([*args, "--historical", "--html", str(out)]) == 2 and "--historical" in capsys.readouterr().err
    assert main([*args, "--html", str(saved / "card.json")]) == 2
    assert main([*args, "--out", str(out), "--html", str(out)]) == 2
    assert main([*args, "--html", str(tmp_path / "missing/page.html")]) == 2
    assert main([*args, "--html", str(tmp_path)]) == 2


def test_a_page_that_cannot_be_drawn_is_an_error(run, tmp_path, capsys):  # noqa: F811
    saved = tmp_path / "runs/x/1"
    shutil.copytree(run, saved)
    (saved / "state.json").write_text(json.dumps({"done": True}))
    (saved / "review.yaml").write_text("invalid: The run used the wrong prompt.\n")
    args, out = ["compare", str(tmp_path / "runs")], tmp_path / "page.html"
    assert main(args) == 0
    capsys.readouterr()
    assert main([*args, "--html", str(out)]) == 1 and not out.exists()
    out.write_text("old")
    capsys.readouterr()
    assert main([*args, "--html", str(out)]) == 1 and "earlier" in capsys.readouterr().err and out.read_text() == "old"
