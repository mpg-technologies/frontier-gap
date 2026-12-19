import pytest

from fg.eval.config import EVAL, Backend, ConfigError, load_config
from fg.eval.served import served_by
from fg.harness.adapters import pi
from fg.harness.containers import backend_proxy_env
from fg.harness.types import Session


def test_glimmer_uses_selected_backend_through_all_candidate_roles(tmp_path):
    cfg = load_config()
    local = "pi-glimmer-ollama"
    hosted = "pi-glimmer-openrouter"
    assert set(cfg.backends_for(local)) == {"ollama"}
    assert cfg.backends_for(hosted) == {}
    assert {r.backend for r in cfg.roles.values()} == {"openrouter"}
    for combo in (local, hosted):
        for role in (cfg.combos[combo], cfg.designer(combo), cfg.maintainer(combo)):
            provider = pi.ADAPTER.models_json(role, cfg.prices)["providers"][role.backend]
            model = provider["models"][0]
            session = Session("test", role, tmp_path, tmp_path, "agent", "run")
            argv = pi.ADAPTER.argv(session, "hello")
            assert argv[argv.index("--provider") + 1] == role.backend
            if combo == local:
                assert provider["baseUrl"] == "http://keyproxy/backends/ollama/v1"
                assert "compat" not in model
            else:
                assert provider["baseUrl"] == pi.BASE_URL
                assert model["compat"]["openRouterRouting"]["only"] == ["deepinfra/fp4"]


def test_backend_route_allowlist_and_authentication():
    backends = {"gateway": Backend("FG_URL", ("chat/completions",), "GATEWAY_TOKEN")}
    settings = {"FG_URL": "https://gateway.example/v1", "GATEWAY_TOKEN": "gateway-secret"}
    env = backend_proxy_env(backends, settings)
    routes = env["FG_BACKEND_ROUTES"]
    assert "location = /backends/gateway/v1/chat/completions" in routes
    assert "proxy_pass https://gateway.example/v1/chat/completions;" in routes
    assert "location = /backends/gateway/v1/models" in routes
    assert "location = /backends/gateway/v1/responses" not in routes
    assert 'Authorization "Bearer ${FG_BACKEND_KEY_0}";' in routes
    assert "gateway-secret" not in routes
    assert env["FG_BACKEND_KEY_0"] == "gateway-secret"
    with pytest.raises(ValueError, match="FG_URL"):
        backend_proxy_env(backends, {**settings, "FG_URL": "https://gateway.example/v1; return 200;"})


def test_incompatible_harness_is_rejected(tmp_path):
    for name in ("combos.yaml", "backends.yaml"):
        content = (EVAL / name).read_text()
        (tmp_path / name).write_text(content.replace("harness: pi, backend: ollama", "harness: codex, backend: ollama"))
    with pytest.raises(ConfigError, match="codex requires responses"):
        load_config(tmp_path / "combos.yaml")


def test_non_openrouter_serving_route_is_recorded_without_lookup(tmp_path):
    role = load_config().combos["pi-glimmer-ollama"]
    served, mismatches = served_by({"build": (role, tmp_path)}, "fake")
    assert served == {"build": "configured:ollama"}
    assert mismatches == []
