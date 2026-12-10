from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_ENV, env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://prism:prism@127.0.0.1:5433/prism"
    redis_url: str = "redis://127.0.0.1:6379/0"
    admin_username: str = "admin"
    admin_password_hash: SecretStr = SecretStr("")
    jwt_secret: SecretStr = SecretStr("")
    gemini_api_key: SecretStr | None = None
    alpha_api_key: SecretStr = SecretStr("mock-key-alpha")
    beta_api_key: SecretStr = SecretStr("mock-key-beta")
    # Comma-separated list of exact origins allowed by CORS (never "*").
    console_origin: str = "http://localhost:3100"
    # Optional override of data/gateway.json (e.g. localhost mock URLs when running outside compose).
    gateway_config: Path | None = None


def parse_origins(raw: str) -> list[str]:
    return [o for o in (p.strip() for p in raw.split(",")) if o and o != "*"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
