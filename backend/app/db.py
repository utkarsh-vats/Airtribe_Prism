from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    Table,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CHAR, JSONB, TIMESTAMP, UUID
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

EMBEDDING_DIM = 384
USD = Numeric(20, 9)
_NOW = text("now()")

metadata = MetaData()

virtual_keys = Table(
    "virtual_keys",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("key_hash", CHAR(64), nullable=False, unique=True),
    Column("key_prefix", Text, nullable=False),
    Column("team", Text, nullable=False, unique=True),
    Column("monthly_budget_usd", USD, nullable=False),
    Column("rpm", Integer, nullable=False),
    Column("tpm", Integer),
    Column("allowlist", ARRAY(Text), nullable=False),
    Column("cache_enabled", Boolean, nullable=False),
    Column("cache_threshold", Numeric(4, 3)),
    Column("status", Text, nullable=False, server_default="active"),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=_NOW),
)

model_prices = Table(
    "model_prices",
    metadata,
    Column("model", Text, nullable=False),
    Column("input_per_1m", USD, nullable=False),
    Column("output_per_1m", USD, nullable=False),
    Column("effective_from", Date, nullable=False),
    PrimaryKeyConstraint("model", "effective_from"),
)

request_logs = Table(
    "request_logs",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("key_id", UUID(as_uuid=True)),
    Column("key_fingerprint", Text),
    Column("requested_model", Text, nullable=False),
    Column("resolved_provider", Text),
    Column("resolved_model", Text),
    Column("status", Text, nullable=False),
    Column("prompt_tokens", Integer, nullable=False, server_default="0"),
    Column("completion_tokens", Integer, nullable=False, server_default="0"),
    Column("cost_usd", USD, nullable=False, server_default="0"),  # billed
    Column("provider_cost_usd", USD, nullable=False, server_default="0"),
    Column("cache", Text, nullable=False),
    Column("fallback", Boolean, nullable=False, server_default="false"),
    Column("retries", Integer, nullable=False, server_default="0"),
    Column("route_reason", Text),
    Column("escalated", Boolean, nullable=False, server_default="false"),
    Column("stream", Boolean, nullable=False, server_default="false"),
    Column("latency_ms", Integer, nullable=False),
    Column("upstream_ms", Integer),
    Column("ttft_ms", Integer),
    Column("error_type", Text),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=_NOW),
    Index("ix_request_logs_key_created", "key_id", text("created_at DESC")),
    Index("ix_request_logs_created", text("created_at DESC")),
    Index("ix_request_logs_model_created", "resolved_model", text("created_at DESC")),
)

usage_daily = Table(
    "usage_daily",
    metadata,
    Column("key_id", UUID(as_uuid=True), nullable=False),
    Column("day", Date, nullable=False),
    Column("model", Text, nullable=False),
    Column("requests", Integer, nullable=False, server_default="0"),
    Column("prompt_tokens", BigInteger, nullable=False, server_default="0"),
    Column("completion_tokens", BigInteger, nullable=False, server_default="0"),
    Column("cost_usd", USD, nullable=False, server_default="0"),  # billed
    Column("provider_cost_usd", USD, nullable=False, server_default="0"),
    Column("cache_hits", Integer, nullable=False, server_default="0"),
    Column("rejections", Integer, nullable=False, server_default="0"),
    PrimaryKeyConstraint("key_id", "day", "model"),
)

cache_entries = Table(
    "cache_entries",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("key_id", UUID(as_uuid=True), nullable=False),
    Column("alias", Text, nullable=False),
    Column("sys_hash", CHAR(64), nullable=False),
    Column("guard_hash", CHAR(64), nullable=False),
    Column("embedding", Vector(EMBEDDING_DIM), nullable=False),
    Column("prompt_text", Text, nullable=False),
    Column("response", JSONB, nullable=False),
    Column("served_by", Text, nullable=False),
    Column("hit_count", Integer, nullable=False, server_default="0"),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=_NOW),
    Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
    Index(
        "ix_cache_entries_embedding",
        "embedding",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    ),
    Index("ix_cache_entries_scope", "key_id", "alias", "sys_hash", "guard_hash"),
)


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
