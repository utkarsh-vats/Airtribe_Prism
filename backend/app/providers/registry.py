from collections.abc import Callable

from pydantic import SecretStr

from app.config import GatewayConfig, ProviderConfig
from app.providers.base import ProviderAdapter
from app.providers.openai_compatible import OpenAICompatibleAdapter
from app.settings import Settings

ADAPTERS: dict[str, Callable[[ProviderConfig, str], ProviderAdapter]] = {
    "openai_compatible": OpenAICompatibleAdapter,
}


def _key(settings: Settings, env_name: str) -> str | None:
    value = getattr(settings, env_name.lower(), None)
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    return value or None


def build_providers(cfg: GatewayConfig, settings: Settings) -> dict[str, ProviderAdapter]:
    """Instantiate adapters; optional providers without a key are skipped."""
    out: dict[str, ProviderAdapter] = {}
    for p in cfg.providers:
        key = _key(settings, p.api_key_env)
        if key is None:
            if p.optional:
                continue
            raise ValueError(f"provider {p.name!r}: env var {p.api_key_env} is not set")
        out[p.name] = ADAPTERS[p.adapter](p, key)
    return out
