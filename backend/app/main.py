from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app.api.admin import router as admin_router
from app.api.admin_auth import AdminAuth
from app.api.health import router as health_router
from app.api.v1_chat import chat_validation_handler
from app.api.v1_chat import router as chat_router
from app.api.v1_models import router as models_router
from app.cache.embedder import Embedder
from app.cache.service import CacheService
from app.config import load_config
from app.db import make_engine
from app.errors import install_error_handlers
from app.gateway.auth import Authenticator
from app.gateway.bodylimit import BodyLimitMiddleware
from app.gateway.budget import BudgetTracker
from app.gateway.health import ProviderHealth
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.registry import build_providers
from app.router.classify import Classifier, build_classifier
from app.router.knn import Knn
from app.seed import DATA_DIR
from app.settings import get_settings, parse_origins


async def _build_router(embedder: Embedder) -> Classifier:
    if not embedder.ready:  # signals-only routing: embed() returns None while not warm
        return Classifier(embedder, Knn([], []))
    return await build_classifier(embedder, DATA_DIR / "router_examples.jsonl")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    owned: list[Any] = []
    if not hasattr(app.state, "auth"):  # tests inject their own
        settings = get_settings()
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url)
        app.state.engine = engine
        app.state.redis = redis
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
        embedder = Embedder()
        await embedder.warm_up()
        app.state.cache = CacheService(app.state.engine)
        app.state.pipeline = Pipeline(
            cfg,
            prices,
            build_providers(cfg),
            app.state.budget,
            cache=app.state.cache,
            embedder=embedder,
            classifier=await _build_router(embedder),
            health=ProviderHealth(app.state.redis, cfg.degradation)
            if hasattr(app.state, "redis")
            else None,
        )
    try:
        yield
    finally:
        for close in owned:
            await close()
        for provider in app.state.pipeline.providers.values():
            await provider.aclose()


DEFAULT_MAX_BODY_BYTES = 262144


def _body_limit(app: FastAPI) -> int:
    pipeline = getattr(app.state, "pipeline", None)  # absent before startup / in bare tests
    return pipeline.cfg.limits.max_body_bytes if pipeline else DEFAULT_MAX_BODY_BYTES


EXPOSED_HEADERS = [
    "x-prism-provider",
    "x-prism-cache",
    "x-prism-cache-store",
    "x-prism-max-tokens-adjusted",
    "x-prism-fallback",
    "x-prism-cost-usd",
    "x-prism-request-id",
    "x-prism-route",
    "x-prism-escalated",
    "retry-after",
]


def create_app() -> FastAPI:
    app = FastAPI(title="Prism", lifespan=lifespan)
    app.add_middleware(
        BodyLimitMiddleware,
        limit=lambda _: _body_limit(app),
    )
    # Added last = outermost: even 413s and preflights carry the CORS headers.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=parse_origins(get_settings().console_origin),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["authorization", "content-type"],
        expose_headers=EXPOSED_HEADERS,
    )
    install_error_handlers(app)
    app.add_exception_handler(RequestValidationError, chat_validation_handler)
    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(models_router)
    app.include_router(admin_router)
    return app


app = create_app()
