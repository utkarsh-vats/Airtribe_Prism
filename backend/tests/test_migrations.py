import asyncio

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine


async def _state(url: str) -> tuple[set[str], set[str]]:
    eng = create_async_engine(url)
    try:
        async with eng.connect() as conn:
            cols = await conn.run_sync(
                lambda c: {x["name"] for x in inspect(c).get_columns("request_logs")}
            )
            rows = await conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE tablename = 'request_logs'")
            )
            return cols, {r[0] for r in rows}
    finally:
        await eng.dispose()


def test_ttft_migration_round_trips(test_db_url: str) -> None:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", test_db_url)
    cols, idx = asyncio.run(_state(test_db_url))
    assert "ttft_ms" in cols and "ix_request_logs_model_created" in idx
    command.downgrade(cfg, "0004")
    try:
        cols, idx = asyncio.run(_state(test_db_url))
        assert "ttft_ms" not in cols and "ix_request_logs_model_created" not in idx
        assert "latency_ms" in cols  # predates 0005
    finally:
        command.upgrade(cfg, "head")
    cols, _ = asyncio.run(_state(test_db_url))
    assert "ttft_ms" in cols
