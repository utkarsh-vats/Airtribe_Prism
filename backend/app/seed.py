import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import model_prices, virtual_keys
from app.ids import new_id
from app.metering.pricing import load_prices

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
TENANT_FILES = ("seed_keys.json", "seed_playground.json")
KEY_PREFIX_LEN = 12


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _tenant_row(t: dict[str, Any]) -> dict[str, Any]:
    cache = t["semantic_cache"]
    threshold = cache.get("similarity_threshold")
    return {
        "key_hash": hash_key(t["virtual_key"]),
        "key_prefix": t["virtual_key"][:KEY_PREFIX_LEN],
        "team": t["team"],
        "monthly_budget_usd": Decimal(t["monthly_budget_usd"]),
        "rpm": t["rate_limit"]["requests_per_minute"],
        "tpm": t["rate_limit"].get("tokens_per_minute"),
        "allowlist": t["model_allowlist"],
        "cache_enabled": cache["enabled"],
        "cache_threshold": Decimal(threshold) if threshold is not None else None,
        "status": "active",
    }


def load_tenants(data_dir: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in TENANT_FILES:
        raw = json.loads((data_dir / name).read_text(encoding="utf-8"), parse_float=Decimal)
        rows.extend(_tenant_row(t) for t in raw["tenants"])
    return rows


async def seed(engine: AsyncEngine, data_dir: Path = DATA_DIR, today: date | None = None) -> None:
    """Idempotent: re-running updates rows in place and never duplicates them."""
    effective_from = today or date.today()
    tenants = load_tenants(data_dir)
    prices = load_prices(data_dir / "model_pricing.json")
    async with engine.begin() as conn:
        for row in tenants:
            stmt = insert(virtual_keys).values(id=new_id(), **row)
            update = {k: stmt.excluded[k] for k in row if k != "key_hash"}
            await conn.execute(stmt.on_conflict_do_update(index_elements=["key_hash"], set_=update))
        for model, price in prices.items():
            stmt = insert(model_prices).values(
                model=model,
                input_per_1m=price.input_per_1m,
                output_per_1m=price.output_per_1m,
                effective_from=effective_from,
            )
            await conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=["model", "effective_from"],
                    set_={
                        "input_per_1m": stmt.excluded.input_per_1m,
                        "output_per_1m": stmt.excluded.output_per_1m,
                    },
                )
            )
