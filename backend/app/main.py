from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from redis.asyncio import Redis

from app.api.health import router as health_router
from app.api.v1_chat import router as chat_router
from app.api.v1_models import router as models_router
from app.config import load_config
from app.db import make_engine
from app.errors import install_error_handlers
from app.gateway.auth import Authenticator
from app.gateway.pipeline import Pipeline
from app.metering.pricing import load_prices
from app.providers.registry import build_providers
from app.seed import DATA_DIR
from app.settings import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if not hasattr(app.state, "pipeline"):  # tests inject their own
        prices = load_prices(DATA_DIR / "model_pricing.json")
        cfg = load_config(get_settings().gateway_config or DATA_DIR / "gateway.json", prices)
        app.state.pipeline = Pipeline(cfg, prices, build_providers(cfg))
    owned: list[Any] = []
    if not hasattr(app.state, "auth"):  # tests inject their own
        settings = get_settings()
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url)
        app.state.auth = Authenticator(engine, redis)
        owned = [engine.dispose, redis.aclose]
    try:
        yield
    finally:
        for close in owned:
            await close()
        for provider in app.state.pipeline.providers.values():
            await provider.aclose()


def create_app() -> FastAPI:
    app = FastAPI(title="Prism", lifespan=lifespan)
    install_error_handlers(app)
    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(models_router)
    return app


app = create_app()
