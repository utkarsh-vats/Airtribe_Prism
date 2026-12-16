import json
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.metering.pricing import Price


class ConfigError(Exception):
    """gateway.json is invalid; raised at startup so the process fails fast."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Timeouts(_Strict):
    connect: float
    first_byte: float
    idle: float
    total: float


class ProviderConfig(_Strict):
    name: str
    adapter: Literal["openai_compatible"]
    base_url: str
    api_key_env: str
    optional: bool = False
    timeouts: Timeouts


class ReasoningConfig(_Strict):
    """Per-alias handling for reasoning models, whose reasoning counts inside max_tokens."""

    effort: Literal["low", "medium", "high"] | None = None  # default when the client sends none
    budget_tokens: int | None = Field(default=None, ge=1)  # direct reasoning budget (exclusive)
    min_output_tokens: int | None = Field(default=None, ge=1)  # visible output on top of it

    @model_validator(mode="after")
    def _effort_xor_budget(self) -> ReasoningConfig:
        if self.effort is not None and self.budget_tokens is not None:
            raise ValueError("reasoning: effort and budget_tokens are mutually exclusive")
        return self


class AliasConfig(_Strict):
    primary: str | None = None
    reasoning: ReasoningConfig | None = None
    fallbacks: list[str] = []
    route_by_difficulty: dict[Literal["simple", "complex"], str] | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> AliasConfig:
        if (self.primary is None) == (self.route_by_difficulty is None):
            raise ValueError("alias needs exactly one of primary or route_by_difficulty")
        if self.route_by_difficulty is not None:
            if set(self.route_by_difficulty) != {"simple", "complex"}:
                raise ValueError("route_by_difficulty needs both simple and complex")
            if self.fallbacks:
                raise ValueError("a routing alias cannot have fallbacks")
        return self


class RetryConfig(_Strict):
    max_attempts: int
    initial_backoff_ms: int
    backoff_multiplier: float
    jitter: float


class LimitsConfig(_Strict):
    max_body_bytes: int
    max_messages: int
    max_tokens_ceiling: dict[str, int]


class PricingConfig(_Strict):
    """Service margin: tenants are billed provider cost x (1 + pct/100); strings parse to Decimal."""

    default_markup_pct: Decimal = Decimal(0)
    provider_markup_pct: dict[str, Decimal] = {}

    def markup_for(self, provider: str) -> Decimal:
        return self.provider_markup_pct.get(provider, self.default_markup_pct)


class DegradationConfig(_Strict):
    """Thresholds for the display-only provider health view (window in seconds)."""

    window_s: int = 60
    error_rate: float = 0.5
    p95_ms: int = 5000


class GatewayConfig(_Strict):
    providers: list[ProviderConfig]
    model_aliases: dict[str, AliasConfig]
    retry: RetryConfig
    failover_deadline_s: float
    limits: LimitsConfig
    pricing: PricingConfig = PricingConfig()
    degradation: DegradationConfig = DegradationConfig()
    # team name (or "*" for all keys) -> cosine threshold; beats the key's seeded value (S14).
    cache_threshold_overrides: dict[str, float] = {}


def _check_target(target: str, where: str, providers: set[str], prices: dict[str, Price]) -> None:
    provider, sep, model = target.partition("/")
    if not sep or not model:
        raise ConfigError(f"{where}: target {target!r} must be 'provider/model'")
    if provider not in providers:
        raise ConfigError(f"{where}: unknown provider {provider!r} in {target!r}")
    if model not in prices:
        raise ConfigError(f"{where}: model {model!r} has no entry in the price table")


def validate_config(cfg: GatewayConfig, prices: dict[str, Price]) -> None:
    names = [p.name for p in cfg.providers]
    if len(set(names)) != len(names):
        raise ConfigError("duplicate provider name")
    providers = set(names)
    markups = [
        ("default", cfg.pricing.default_markup_pct),
        *cfg.pricing.provider_markup_pct.items(),
    ]
    for where, pct in markups:
        if not pct.is_finite() or pct < 0:
            raise ConfigError(f"pricing: markup for {where!r} must be a non-negative number")
    for name in cfg.pricing.provider_markup_pct:
        if name not in providers:
            raise ConfigError(f"pricing: unknown provider {name!r}")
    for alias, a in cfg.model_aliases.items():
        if a.primary is not None:
            for target in [a.primary, *a.fallbacks]:
                _check_target(target, f"alias {alias!r}", providers, prices)
        else:
            assert a.route_by_difficulty is not None
            for level, target in a.route_by_difficulty.items():
                routed = cfg.model_aliases.get(target)
                if routed is None or routed.primary is None:
                    raise ConfigError(
                        f"alias {alias!r}: {level} routes to {target!r}, which is not a direct alias"
                    )
    for alias in cfg.limits.max_tokens_ceiling:
        if alias not in cfg.model_aliases:
            raise ConfigError(f"max_tokens_ceiling: unknown alias {alias!r}")


def load_config(path: Path, prices: dict[str, Price]) -> GatewayConfig:
    try:
        cfg = GatewayConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise ConfigError(f"cannot load {path.name}: {exc}") from exc
    validate_config(cfg, prices)
    return cfg
