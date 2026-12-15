import pytest
import yaml

from fg.omnigent.config import (ConfigError, Price, agent_config, config_hash, cost_usd, load_config,
                                load_prices)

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
combos:
  a: {harness: claude-sdk, model: anthropic/claude-opus-5.5, provider: anthropic}
maintainer: {max_minutes: 45, max_cost_usd: 8}
roles:
  simuser: {harness: pi, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_cost_usd: 2}
  reviewer: {harness: pi, model: openai/gpt-6.2-sol, provider: openai, reasoning_effort: medium, max_minutes: 20, max_cost_usd: 3}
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
        assert (r.harness, r.model, r.provider, r.reasoning_effort) == ("pi", "openai/gpt-6.2-sol", "openai", "medium")
    assert {r.name for r in cfg.all_roles()} >= {"fg-maint-claude-opus", "fg-maint-pi-deepseek", "fg-simuser"}
    r = cfg.roles["reviewer"]
    assert (r.budget.max_minutes, r.budget.max_cost_usd) == (20, 3)
    assert cfg.roles["simuser"].budget.max_cost_usd == 2
    assert "deepseek/deepseek-chat" in cfg.prices


def test_rejects_skills_key(tmp_path):
    p = write(tmp_path, GOOD.replace("provider: anthropic}\nmaintainer",
                                     "provider: anthropic, skills: true}\nmaintainer"))
    with pytest.raises(ConfigError, match="skills"):
        load_config(p)


def test_rejects_missing_model(tmp_path):
    with pytest.raises(ConfigError, match="model"):
        load_config(write(tmp_path, GOOD.replace("a: {harness: claude-sdk, model: anthropic/claude-opus-5.5, ",
                                                 "a: {harness: claude-sdk, ")))


def test_rejects_unknown_baseline(tmp_path):
    with pytest.raises(ConfigError, match="baseline"):
        load_config(write(tmp_path, GOOD.replace("baseline: a", "baseline: zzz")))


def test_config_rejects_unpriced_model(tmp_path):
    with pytest.raises(ConfigError, match="mystery/model"):
        load_config(write(tmp_path, GOOD.replace("model: anthropic/claude-opus-5.5, provider: anthropic}\nmaintainer",
                                                 "model: mystery/model, provider: anthropic}\nmaintainer")))


def test_builder_configs_differ_only_in_harness_model_name():
    cfg = load_config()
    a = yaml.safe_load(agent_config(cfg.combos["claude-opus"]))
    b = yaml.safe_load(agent_config(cfg.combos["pi-deepseek"]))
    assert "os_env" in a and "os_env" in b
    assert a["os_env"]["sandbox"] == {"type": "none"}
    assert a["name"] != b["name"]
    assert a["executor"]["config"]["harness"] != b["executor"]["config"]["harness"]
    assert a["executor"]["model"] != b["executor"]["model"]
    for d in (a, b):
        d["name"] = ""
        d["executor"]["config"]["harness"] = ""
        d["executor"]["model"] = ""
    assert a == b


def test_role_configs_render():
    cfg = load_config()
    sim = yaml.safe_load(agent_config(cfg.roles["simuser"]))
    assert sim["name"] == "fg-simuser" and "os_env" not in sim
    d = yaml.safe_load(agent_config(cfg.roles["reviewer"]))
    assert d["name"] == "fg-reviewer" and "os_env" in d
    d = yaml.safe_load(agent_config(cfg.maintainer("pi-deepseek")))
    assert d["name"] == "fg-maint-pi-deepseek" and "os_env" in d
    assert d["executor"]["config"]["harness"] == "pi" and d["executor"]["model"] == "deepseek/deepseek-v4.1-flash-1017"


def test_rejects_unknown_reasoning_effort(tmp_path):
    with pytest.raises(ConfigError, match="reasoning_effort"):
        load_config(write(tmp_path, GOOD.replace("reasoning_effort: medium, max_cost_usd: 2",
                                                 "reasoning_effort: extreme, max_cost_usd: 2")))


def test_rejects_missing_maintainer_budget(tmp_path):
    with pytest.raises(ConfigError, match="maintainer"):
        load_config(write(tmp_path, GOOD.replace("maintainer: {max_minutes: 45, max_cost_usd: 8}\n", "")))


def test_hash_changes_with_config():
    cfg = load_config()
    t1 = agent_config(cfg.combos["claude-opus"])
    t2 = agent_config(cfg.combos["pi-deepseek"])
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
