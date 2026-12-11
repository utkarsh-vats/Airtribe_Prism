import os
from collections.abc import Callable
from pathlib import Path

from dotenv import dotenv_values

from app.config import GatewayConfig, ProviderConfig
from app.providers.base import ProviderAdapter
from app.providers.openai_compatible import OpenAICompatibleAdapter
from app.settings import ROOT_ENV

ADAPTERS: dict[str, Callable[[ProviderConfig, str], ProviderAdapter]] = {
    "openai_compatible": OpenAICompatibleAdapter,
}


def resolve_key(env_name: str, env_file: Path = ROOT_ENV) -> str | None:
    """Look up a provider key by env var name: process environment first, then the root .env."""
    value = os.environ.get(env_name)
    if not value and env_file.is_file():
        value = dotenv_values(env_file).get(env_name)
    return value or None


def build_providers(cfg: GatewayConfig, env_file: Path = ROOT_ENV) -> dict[str, ProviderAdapter]:
    """Instantiate adapters; optional providers without a key are skipped."""
    out: dict[str, ProviderAdapter] = {}
    for p in cfg.providers:
        key = resolve_key(p.api_key_env, env_file)
        if key is None:
            if p.optional:
                continue
            raise ValueError(f"provider {p.name!r}: env var {p.api_key_env} is not set")
        out[p.name] = ADAPTERS[p.adapter](p, key)
    return out
