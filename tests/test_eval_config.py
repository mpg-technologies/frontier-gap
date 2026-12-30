import pytest

from fg.eval.config import ConfigError, Price, config_hash, cost_usd, load_config, load_prices, reply_limit, _role

OPUS_USAGE = {"anthropic/claude-opus-5.5": {"input_tokens": 8, "output_tokens": 145,
                                             "cache_read_input_tokens": 14100,
                                             "cache_creation_input_tokens": 7313, "total_cost_usd": None}}


def write(tmp_path, text):
    p = tmp_path / "combos.yaml"
    p.write_text(text)
    return p


GOOD = """
baseline: a
defaults: {max_minutes: 90, max_cost_usd: 15}
design: {max_minutes: 30, max_cost_usd: 5}
combos:
  a: {harness: claude-code, model: anthropic/claude-opus-5.5, provider: anthropic}
maintainer: {max_minutes: 45, max_cost_usd: 8}
roles:
  simuser: {harness: codex, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_cost_usd: 2}
  reviewer: {harness: codex, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_minutes: 20, max_cost_usd: 3}
"""


def test_loads_kit_combos():
    cfg = load_config()
    assert cfg.baseline == "claude-opus"
    c = cfg.combos["pi-deepseek"]
    assert (c.harness, c.model, c.name) == ("pi", "deepseek/deepseek-v4.1-flash-1017", "fg-build-pi-deepseek")
    assert c.provider == "deepinfra/fp8"
    assert {r.provider for r in cfg.all_roles() if r.model.startswith("anthropic/")} == {"anthropic"}
    assert (c.budget.max_minutes, c.budget.max_cost_usd) == (90, 15)
    assert "maintainer" not in cfg.roles  # the maintainer is each combo's own harness and model
    m = cfg.maintainer("pi-deepseek")
    assert (m.name, m.harness, m.model, m.provider) == ("fg-maint-pi-deepseek", "pi", c.model, "deepinfra/fp8")
    assert (m.budget.max_minutes, m.budget.max_cost_usd, m.reasoning_effort) == (45, 8, None)
    for k in ("simuser", "reviewer"):  # judge and simulated user: one model outside both combos' vendors
        r = cfg.roles[k]
        assert (r.harness, r.model, r.provider, r.reasoning_effort) == ("codex", "openai/gpt-6.2-sol", "openai", "medium")
    assert {r.name for r in cfg.all_roles()} >= {"fg-maint-claude-opus", "fg-maint-pi-deepseek", "fg-simuser"}
    r = cfg.roles["reviewer"]
    assert (r.budget.max_minutes, r.budget.max_cost_usd) == (20, 3)
    assert cfg.roles["simuser"].budget.max_cost_usd == 2
    assert "deepseek/deepseek-chat" in cfg.prices


def test_unknown_harness_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match="claude-code, pi, codex"):
        load_config(write(tmp_path, GOOD.replace("harness: claude-code", "harness: claude-sdk")))


def test_design_budget_is_required(tmp_path):
    with pytest.raises(ConfigError, match="design"):
        load_config(write(tmp_path, GOOD.replace("design: {max_minutes: 30, max_cost_usd: 5}\n", "")))


def test_designer_is_the_combo():
    cfg = load_config()
    d = cfg.designer("pi-deepseek")
    assert (d.name, d.harness, d.model, d.provider) == ("fg-design-pi-deepseek", "pi",
                                                        "deepseek/deepseek-v4.1-flash-1017", "deepinfra/fp8")
    assert (d.budget.max_minutes, d.budget.max_cost_usd) == (30, 5)
    assert {"fg-design-claude-opus", "fg-design-pi-deepseek"} <= {r.name for r in cfg.all_roles()}


def test_pi_model_needs_limits(tmp_path):
    prices = tmp_path / "prices.yaml"
    prices.write_text("deepseek/x: {input: 1, output: 1}\nopenai/gpt-6.2-sol: {input: 1, output: 1}\n"
                      "anthropic/claude-opus-5.5: {input: 1, output: 1}\n")
    text = GOOD.replace("model: anthropic/claude-opus-5.5, provider: anthropic",
                        "model: deepseek/x, provider: deepinfra/fp8").replace("harness: claude-code", "harness: pi")
    with pytest.raises(ConfigError, match="context_window"):
        load_config(write(tmp_path, text))
    prices.write_text(prices.read_text().replace("deepseek/x: {input: 1, output: 1}",
                                                 "deepseek/x: {input: 1, output: 1, context_window: 9, max_tokens: 3}"))
    assert load_config(tmp_path / "combos.yaml").combos["a"].harness == "pi"


def test_reply_limit_belongs_to_the_route():
    cfg = load_config()
    limit = {k: reply_limit(r, cfg.prices) for k, r in cfg.combos.items()}
    assert limit["pi-qwen4-35b"] == 943718 and limit["pi-qwen4-35b-morph"] == 131072  # one model, two providers
    assert limit["pi-mistral-5-flash"] == 262144 and limit["pi-deepseek-1214"] == 393216
    assert limit["claude-opus"] == limit["claude-deepseek-1214"] == 128000  # Claude Code sends no more
    assert limit["pi-glimmer-ollama"] == limit["pi-glimmer-openrouter"] == 8192
    assert reply_limit(cfg.roles["simuser"], cfg.prices) is None  # Codex is left alone


@pytest.mark.parametrize("harness", ["pi", "claude-code"])
def test_a_route_without_a_reply_limit_is_rejected(tmp_path, harness):
    (tmp_path / "prices.yaml").write_text("openai/gpt-6.2-sol: {input: 1, output: 1}\n"
        "anthropic/claude-opus-5.5: {input: 1, output: 1, context_window: 9, max_tokens: {elsewhere: 5}}\n")
    with pytest.raises(ConfigError, match="max_tokens.*anthropic"):
        load_config(write(tmp_path, GOOD.replace("harness: claude-code", f"harness: {harness}")))


def test_rejects_skills_key(tmp_path):
    p = write(tmp_path, GOOD.replace("provider: anthropic}\nmaintainer",
                                     "provider: anthropic, skills: true}\nmaintainer"))
    with pytest.raises(ConfigError, match="skills"):
        load_config(p)


def test_rejects_missing_model(tmp_path):
    with pytest.raises(ConfigError, match="model"):
        load_config(write(tmp_path, GOOD.replace("a: {harness: claude-code, model: anthropic/claude-opus-5.5, ",
                                                 "a: {harness: claude-code, ")))


def test_rejects_unknown_baseline(tmp_path):
    with pytest.raises(ConfigError, match="baseline"):
        load_config(write(tmp_path, GOOD.replace("baseline: a", "baseline: zzz")))


def test_config_rejects_unpriced_model(tmp_path):
    with pytest.raises(ConfigError, match="mystery/model"):
        load_config(write(tmp_path, GOOD.replace("model: anthropic/claude-opus-5.5, provider: anthropic}\nmaintainer",
                                                 "model: mystery/model, provider: anthropic}\nmaintainer")))


@pytest.mark.parametrize("harness,effort", [("pi", "max"), ("claude-code", "none")])
def test_rejects_a_reasoning_effort_the_harness_cannot_send(harness, effort):
    spec = {"harness": harness, "model": "m/x", "provider": "p", "reasoning_effort": effort}
    with pytest.raises(ConfigError, match=f"{harness} has no reasoning_effort"):
        _role("fg-build-x", spec, {}, "combo x", {})


def test_rejects_unknown_reasoning_effort(tmp_path):
    with pytest.raises(ConfigError, match="reasoning_effort"):
        load_config(write(tmp_path, GOOD.replace("reasoning_effort: medium, max_cost_usd: 2",
                                                 "reasoning_effort: extreme, max_cost_usd: 2")))


def test_rejects_missing_maintainer_budget(tmp_path):
    with pytest.raises(ConfigError, match="maintainer"):
        load_config(write(tmp_path, GOOD.replace("maintainer: {max_minutes: 45, max_cost_usd: 8}\n", "")))


def test_hash_changes_with_config():
    t1, t2 = "model = a\n", "model = b\n"
    assert len(config_hash(t1)) == 12 and config_hash(t1) == config_hash(t1)
    assert config_hash(t1) != config_hash(t2)


def test_cost_usd_opus_example():
    assert cost_usd(OPUS_USAGE, load_prices()) == pytest.approx(0.042317)  # 7313 * 5 / 1e6 = 0.036565


def test_cost_uses_input_price_when_no_cache_price():
    usage = {"deepseek/deepseek-chat": {"cache_read_input_tokens": 1_000_000}}
    assert cost_usd(usage, load_prices()) == pytest.approx(0.32)


def test_cost_empty_is_zero():
    assert cost_usd(None, {}) == 0.0 and cost_usd({}, {}) == 0.0


def test_cost_unknown_model_raises():
    with pytest.raises(ConfigError, match="no/such"):
        cost_usd({"no/such": {"input_tokens": 1}}, {"x": Price(1, 1)})


def test_rejects_missing_provider(tmp_path):
    with pytest.raises(ConfigError, match="provider"):
        load_config(write(tmp_path, GOOD.replace(", provider: anthropic}\nmaintainer", "}\nmaintainer")))


def test_every_claude_code_combo_names_its_reasoning_level():
    """Left to the default, a Claude Code update could change it and quietly break comparisons."""
    combos = load_config().combos.values()
    levels = {c.name: c.reasoning_effort for c in combos if c.harness == "claude-code"}
    assert levels.pop("fg-build-claude-opus-medium") == "medium"
    assert len(levels) == 4 and set(levels.values()) == {"high"}
