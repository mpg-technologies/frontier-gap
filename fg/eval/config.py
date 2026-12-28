"""The kit's run configuration: combos, roles, budgets and prices (kit/eval)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from fg import KIT

EVAL = KIT / "eval"


def read_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.removeprefix("export ").split("=", 1)
        env[k.strip()] = v.strip().strip("'\"")
    return env


class ConfigError(ValueError):
    pass


@dataclass
class Budget:
    max_minutes: float | None
    max_cost_usd: float | None


@dataclass
class Role:
    name: str
    harness: str
    model: str
    budget: Budget
    provider: str | None = None  # OpenRouter upstream pin, applied outside the kit (see combos.yaml)
    reasoning_effort: str | None = None  # sent with each session this role creates; None: the harness default
    backend: str = "openrouter"


@dataclass(frozen=True)
class Backend:
    base_url_env: str
    apis: tuple[str, ...]
    api_key_env: str | None = None


@dataclass
class Price:
    input: float
    output: float
    cache_read: float | None = None
    cache_write: float | None = None
    context_window: int | None = None  # Pi's models.json needs it
    max_tokens: int | dict[str, int] | None = None  # the longest reply, per provider pin (a number: on every route)
    lower_limit: bool = False  # max_tokens is below the endpoint's on purpose; `fg doctor` accepts that


HARNESS_API = {"claude-code": "messages", "pi": "chat/completions", "codex": "responses"}
HARNESSES = tuple(HARNESS_API)
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# What each harness's own switch accepts (Codex passes any level through); the model's list is checked by `fg doctor`.
HARNESS_EFFORTS = {"claude-code": ("low", "medium", "high", "xhigh", "max"),
                   "pi": ("none", "minimal", "low", "medium", "high", "xhigh"), "codex": EFFORTS}

# The most a harness asks for, whatever it is told (checked offline in tests/test_reply_limits.py). Codex,
# used only for the fixed roles, is not told anything.
HARNESS_MAX_REPLY = {"claude-code": 128000, "pi": None}


def route_limit(role: Role, prices: dict[str, Price]) -> int | None:
    """The longest reply set in prices.yaml for the role's model at its provider."""
    price = prices.get(role.model)
    limit = price.max_tokens if price else None
    return limit.get(role.provider) if isinstance(limit, dict) else limit


def reply_limit(role: Role, prices: dict[str, Price]) -> int | None:
    """The longest reply to ask for: the route's own limit, or the harness's maximum if that is lower. None when the
    harness is left at its default."""
    limit = route_limit(role, prices)
    if role.harness not in HARNESS_MAX_REPLY or limit is None:
        return None
    return min(limit, HARNESS_MAX_REPLY[role.harness] or limit)


@dataclass
class KitConfig:
    baseline: str
    combos: dict[str, Role]
    roles: dict[str, Role]  # simuser, reviewer: fixed across every run
    prices: dict[str, Price]
    maintainer_budget: Budget = field(default_factory=lambda: Budget(None, None))  # per CR
    design_budget: Budget = field(default_factory=lambda: Budget(None, None))  # the design session
    backends: dict[str, Backend] = field(default_factory=dict)

    def maintainer(self, combo: str) -> Role:
        """The CRs run on the combo's own harness and model, so the whole run is one model's work."""
        c = self.combos[combo]
        return Role(f"fg-maint-{combo}", c.harness, c.model, self.maintainer_budget,
                    c.provider, c.reasoning_effort, c.backend)

    def designer(self, combo: str) -> Role:
        """The design session runs on the combo's own harness and model."""
        c = self.combos[combo]
        return Role(f"fg-design-{combo}", c.harness, c.model, self.design_budget,
                    c.provider, c.reasoning_effort, c.backend)

    def backends_for(self, combo: str | None) -> dict[str, Backend]:
        roles = self.combos.values() if combo is None else [self.combos[combo]]
        return {r.backend: self.backends[r.backend] for r in [*roles, *self.roles.values()]
                if r.backend != "openrouter"}

    def all_roles(self) -> list[Role]:
        return [*self.combos.values(), *(self.designer(k) for k in self.combos),
                *(self.maintainer(k) for k in self.combos), *self.roles.values()]


def load_prices(path: Path = EVAL / "prices.yaml") -> dict[str, Price]:
    raw = yaml.safe_load(path.read_text()) or {}
    try:
        return {model: Price(**p) for model, p in raw.items()}
    except TypeError as e:
        raise ConfigError(f"bad price entry in {path}: {e}") from e


def load_backends(path: Path) -> dict[str, Backend]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping of backend names")
    backends = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", name) or name == "openrouter":
            raise ConfigError(f"{path}: invalid or reserved backend name {name!r}")
        if not isinstance(spec, dict) or spec.keys() - {"base_url_env", "apis", "api_key_env"}:
            raise ConfigError(f"backend {name}: expected base_url_env, apis and an optional api_key_env")
        base, apis, key = (spec.get(k) for k in ("base_url_env", "apis", "api_key_env"))
        for variable in [base, *([key] if key is not None else [])]:
            if not isinstance(variable, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", variable):
                raise ConfigError(f"backend {name}: expected environment variable names")
        if not isinstance(apis, list) or not apis or any(a not in HARNESS_API.values() for a in apis):
            raise ConfigError(f"backend {name}: declare supported apis from {', '.join(HARNESS_API.values())}")
        backends[name] = Backend(base, tuple(dict.fromkeys(apis)), key)
    return backends


def _role(name: str, spec: dict, defaults: dict, where: str, backends: dict[str, Backend]) -> Role:
    if "skills" in spec:
        raise ConfigError(f"{where}: 'skills' is not supported yet")
    for key in ("harness", "model"):
        if not spec.get(key):
            raise ConfigError(f"{where}: missing {key}")
    if spec["harness"] not in HARNESSES:
        raise ConfigError(f"{where}: harness {spec['harness']!r} is not one of {', '.join(HARNESSES)}")
    backend = spec.get("backend", "openrouter")
    provider = spec.get("provider")
    if backend == "openrouter":
        if not provider:
            raise ConfigError(f"{where}: missing OpenRouter provider pin")
    else:
        if not isinstance(backend, str) or backend not in backends:
            raise ConfigError(f"{where}: unknown backend {backend!r}")
        if provider is not None:
            raise ConfigError(f"{where}: provider pins apply to OpenRouter")
        api = HARNESS_API[spec["harness"]]
        if api not in backends[backend].apis:
            raise ConfigError(f"{where}: {spec['harness']} requires {api}; backend {backend} does not declare it")
    effort = spec.get("reasoning_effort")
    if effort is not None and effort not in EFFORTS:
        raise ConfigError(f"{where}: reasoning_effort {effort!r} is not one of {', '.join(EFFORTS)}")
    if effort is not None and effort not in HARNESS_EFFORTS[spec["harness"]]:
        raise ConfigError(f"{where}: {spec['harness']} has no reasoning_effort {effort!r}; it accepts "
                          f"{', '.join(HARNESS_EFFORTS[spec['harness']])}")
    return Role(name, spec["harness"], spec["model"],
                Budget(spec.get("max_minutes", defaults.get("max_minutes")),
                       spec.get("max_cost_usd", defaults.get("max_cost_usd"))),
                provider, effort, backend)


def load_config(path: Path = EVAL / "combos.yaml") -> KitConfig:
    raw = yaml.safe_load(path.read_text()) or {}
    defaults = raw.get("defaults") or {}
    backends = load_backends(path.with_name("backends.yaml"))
    combos = {k: _role(f"fg-build-{k}", v or {}, defaults, f"combo {k}", backends)
              for k, v in (raw.get("combos") or {}).items()}
    # Roles carry their own budgets; the combo defaults do not apply to them.
    roles = {k: _role(f"fg-{k}", v or {}, {}, f"role {k}", backends) for k, v in (raw.get("roles") or {}).items()}
    if "maintainer" in roles:
        raise ConfigError("the maintainer is each combo's own harness and model: give only its budget, under "
                          "top-level 'maintainer', not a role")
    mb = raw.get("maintainer")
    if not isinstance(mb, dict):
        raise ConfigError("missing top-level maintainer budget: {max_minutes, max_cost_usd}")
    db = raw.get("design")
    if not isinstance(db, dict):
        raise ConfigError("missing top-level design budget: {max_minutes, max_cost_usd}")
    baseline = raw.get("baseline")
    if baseline not in combos:
        raise ConfigError(f"baseline {baseline!r} is not a combo")
    prices = load_prices(path.parent / "prices.yaml") if (path.parent / "prices.yaml").exists() else load_prices()
    for r in [*combos.values(), *roles.values()]:
        if r.model not in prices:
            raise ConfigError(f"model {r.model} ({r.name}) has no entry in prices.yaml")
        if r.harness == "pi" and not prices[r.model].context_window:
            raise ConfigError(f"model {r.model} ({r.name}) runs on pi: prices.yaml needs context_window")
        if r.harness in HARNESS_MAX_REPLY and not reply_limit(r, prices):
            raise ConfigError(f"model {r.model} ({r.name}): prices.yaml needs max_tokens for {r.provider or r.backend}")
    return KitConfig(baseline, combos, roles, prices, Budget(mb.get("max_minutes"), mb.get("max_cost_usd")),
                     Budget(db.get("max_minutes"), db.get("max_cost_usd")), backends)


def config_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def cost_usd(usage_by_model: dict | None, prices: dict[str, Price]) -> float:
    total = 0.0
    for model, u in (usage_by_model or {}).items():
        p = prices.get(model)
        if p is None:
            raise ConfigError(f"no price for model {model}")
        u = u or {}
        total += (u.get("input_tokens") or 0) * p.input
        total += (u.get("output_tokens") or 0) * p.output
        total += (u.get("cache_read_input_tokens") or 0) * (p.input if p.cache_read is None else p.cache_read)
        total += (u.get("cache_creation_input_tokens") or 0) * (p.input if p.cache_write is None else p.cache_write)
    return total / 1e6
