import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from redis.asyncio import Redis

from app.api.admin import router as admin_router
from app.api.admin_auth import AdminAuth
from app.api.health import router as health_router
from app.api.v1_chat import chat_validation_handler
from app.api.v1_chat import router as chat_router
from app.api.v1_models import router as models_router
from app.config import load_config
from app.db import make_engine
from app.errors import install_error_handlers
from app.gateway.auth import Authenticator
from app.gateway.budget import BudgetTracker
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.registry import build_providers
from app.seed import DATA_DIR
from app.settings import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    owned: list[Any] = []
    if not hasattr(app.state, "auth"):  # tests inject their own
        settings = get_settings()
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url)
        app.state.engine = engine
        app.state.admin = AdminAuth.from_settings(settings)
        app.state.auth = Authenticator(engine, redis)
        app.state.limiter = RateLimiter(redis)
        app.state.budget = BudgetTracker(redis, engine)
        app.state.usage = UsageWriter(engine)
        app.state.usage.start()
        owned = [app.state.usage.stop, engine.dispose, redis.aclose]  # flush before closing
    if not hasattr(app.state, "pipeline"):  # tests inject their own
        prices = load_prices(DATA_DIR / "model_pricing.json")
        cfg = load_config(get_settings().gateway_config or DATA_DIR / "gateway.json", prices)
        app.state.pipeline = Pipeline(cfg, prices, build_providers(cfg), app.state.budget)
    try:
        yield
    finally:
        for close in owned:
            await close()
        for provider in app.state.pipeline.providers.values():
            await provider.aclose()


class _RedactKeyParam(logging.Filter):
    """The admin API accepts a raw virtual key as `?key=`; keep it out of access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                re.sub(r"([?&]key=)[^&\s]*", r"[redacted]", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactKeyParam())


def create_app() -> FastAPI:
    app = FastAPI(title="Prism", lifespan=lifespan)
    install_error_handlers(app)
    app.add_exception_handler(RequestValidationError, chat_validation_handler)
    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(models_router)
    app.include_router(admin_router)
    return app


app = create_app()
