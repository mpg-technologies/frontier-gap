"""The kit's run configuration: combos, roles, budgets and prices (kit/eval)."""
from __future__ import annotations

import hashlib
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


@dataclass
class Price:
    input: float
    output: float
    cache_read: float | None = None
    cache_write: float | None = None
    context_window: int | None = None  # Pi's models.json needs both limits
    max_tokens: int | None = None


HARNESSES = ("claude-code", "pi", "codex")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass
class KitConfig:
    baseline: str
    combos: dict[str, Role]
    roles: dict[str, Role]  # simuser, reviewer: fixed across every run
    prices: dict[str, Price]
    maintainer_budget: Budget = field(default_factory=lambda: Budget(None, None))  # per CR
    design_budget: Budget = field(default_factory=lambda: Budget(None, None))  # the design session

    def maintainer(self, combo: str) -> Role:
        """The CRs run on the combo's own harness and model, so the whole run is one model's work."""
        c = self.combos[combo]
        return Role(f"fg-maint-{combo}", c.harness, c.model, self.maintainer_budget, c.provider, c.reasoning_effort)

    def designer(self, combo: str) -> Role:
        """The design session runs on the combo's own harness and model."""
        c = self.combos[combo]
        return Role(f"fg-design-{combo}", c.harness, c.model, self.design_budget, c.provider, c.reasoning_effort)

    def all_roles(self) -> list[Role]:
        return [*self.combos.values(), *(self.designer(k) for k in self.combos),
                *(self.maintainer(k) for k in self.combos), *self.roles.values()]


def load_prices(path: Path = EVAL / "prices.yaml") -> dict[str, Price]:
    raw = yaml.safe_load(path.read_text()) or {}
    try:
        return {model: Price(**p) for model, p in raw.items()}
    except TypeError as e:
        raise ConfigError(f"bad price entry in {path}: {e}") from e


def _role(name: str, spec: dict, defaults: dict, where: str) -> Role:
    if "skills" in spec:
        raise ConfigError(f"{where}: 'skills' is not supported yet")
    for key in ("harness", "model", "provider"):
        if not spec.get(key):
            raise ConfigError(f"{where}: missing {key}")
    if spec["harness"] not in HARNESSES:
        raise ConfigError(f"{where}: harness {spec['harness']!r} is not one of {', '.join(HARNESSES)}")
    effort = spec.get("reasoning_effort")
    if effort is not None and effort not in EFFORTS:
        raise ConfigError(f"{where}: reasoning_effort {effort!r} is not one of {', '.join(EFFORTS)}")
    return Role(name, spec["harness"], spec["model"],
                Budget(spec.get("max_minutes", defaults.get("max_minutes")),
                       spec.get("max_cost_usd", defaults.get("max_cost_usd"))),
                spec["provider"], effort)


def load_config(path: Path = EVAL / "combos.yaml") -> KitConfig:
    raw = yaml.safe_load(path.read_text()) or {}
    defaults = raw.get("defaults") or {}
    combos = {k: _role(f"fg-build-{k}", v or {}, defaults, f"combo {k}")
              for k, v in (raw.get("combos") or {}).items()}
    # Roles carry their own budgets; the combo defaults do not apply to them.
    roles = {k: _role(f"fg-{k}", v or {}, {}, f"role {k}") for k, v in (raw.get("roles") or {}).items()}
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
        if r.harness == "pi" and not (prices[r.model].context_window and prices[r.model].max_tokens):
            raise ConfigError(f"model {r.model} ({r.name}) runs on pi: prices.yaml needs context_window and max_tokens")
    return KitConfig(baseline, combos, roles, prices, Budget(mb.get("max_minutes"), mb.get("max_cost_usd")),
                     Budget(db.get("max_minutes"), db.get("max_cost_usd")))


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
