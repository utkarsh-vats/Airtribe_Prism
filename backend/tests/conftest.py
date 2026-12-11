import asyncio
from collections.abc import AsyncIterator, Iterator

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import make_engine
from app.settings import get_settings

TEST_DB = "prism_test"


async def _reset_database(admin_dsn: str, *, create: bool) -> None:
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        if create:
            await conn.execute(f"CREATE DATABASE {TEST_DB}")
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def test_db_url() -> Iterator[str]:
    """A throwaway database on the compose Postgres, migrated to head (dev data untouched)."""
    url = make_url(get_settings().database_url)
    admin_dsn = url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    asyncio.run(_reset_database(admin_dsn, create=True))
    test_url = url.set(database=TEST_DB).render_as_string(hide_password=False)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", test_url)
    command.upgrade(cfg, "head")
    yield test_url
    asyncio.run(_reset_database(admin_dsn, create=False))


@pytest.fixture
async def engine(test_db_url: str) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(test_db_url)
    yield eng
    await eng.dispose()
