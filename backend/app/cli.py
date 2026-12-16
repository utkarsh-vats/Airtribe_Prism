import argparse
import asyncio
import getpass
import sys
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pwdlib import PasswordHash
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import make_engine
from app.seed import DATA_DIR, seed
from app.settings import get_settings

DEMO_TEAM = "budget-demo"


async def _seed() -> None:
    engine = make_engine(get_settings().database_url)
    try:
        await seed(engine)
    finally:
        await engine.dispose()
    print("seeded tenants and prices")


async def set_allowlist(engine: AsyncEngine, team: str, aliases: list[str]) -> int:
    """Replace one team's allowlist (seed is insert-only, so existing rows need this). Returns rows changed."""
    from sqlalchemy import update

    from app.config import ConfigError, load_config
    from app.db import virtual_keys
    from app.metering.pricing import load_prices

    cfg = load_config(DATA_DIR / "gateway.json", load_prices(DATA_DIR / "model_pricing.json"))
    unknown = [a for a in aliases if a not in cfg.model_aliases]
    if unknown:
        raise ConfigError(f"unknown alias(es): {', '.join(unknown)}")
    async with engine.begin() as conn:
        result = await conn.execute(
            update(virtual_keys).where(virtual_keys.c.team == team).values(allowlist=aliases)
        )
    return result.rowcount


async def reset_demo(engine: AsyncEngine, redis: Any, now: datetime | None = None) -> int:
    """Re-arm the budget-demo key: drop its Redis month counter and this month's usage_daily rows.

    Returns the number of usage_daily rows deleted. request_logs are left alone (history).
    """
    from sqlalchemy import delete, select

    from app.db import usage_daily, virtual_keys
    from app.gateway.budget import BudgetTracker, _month_bounds

    now = now or datetime.now(UTC)
    first, nxt = _month_bounds(now)
    async with engine.begin() as conn:
        key_id = (
            await conn.execute(select(virtual_keys.c.id).where(virtual_keys.c.team == DEMO_TEAM))
        ).scalar_one_or_none()
        if key_id is None:
            raise SystemExit(f"no key for team {DEMO_TEAM!r}; run seed first")
        deleted = await conn.execute(
            delete(usage_daily).where(
                usage_daily.c.key_id == key_id, usage_daily.c.day >= first, usage_daily.c.day < nxt
            )
        )
    await redis.delete(BudgetTracker.counter_key(key_id, now))
    return deleted.rowcount


async def purge_refusals(engine: AsyncEngine) -> int:
    """Delete cached entries whose reply is a refusal (same detection as escalation)."""
    from sqlalchemy import delete, select

    from app.db import cache_entries
    from app.gateway.escalation import is_refusal

    c = cache_entries.c
    async with engine.begin() as conn:
        rows = (await conn.execute(select(c.id, c.response))).all()
        ids = [
            r.id for r in rows if is_refusal({"choices": [{"message": r.response.get("message")}]})
        ]
        if ids:
            await conn.execute(delete(cache_entries).where(c.id.in_(ids)))
    return len(ids)


async def purge_cache(engine: AsyncEngine, key_id: UUID | None = None, apply: bool = False) -> int:
    """Count (and with `apply`, delete) cache entries, all or one key's.

    Entries stored before `finish_reason` was kept can't be told apart from good ones, hence all.
    """
    from sqlalchemy import delete, func, select

    from app.db import cache_entries

    c = cache_entries.c
    where = [c.key_id == key_id] if key_id is not None else []
    async with engine.begin() as conn:
        if not apply:
            return (
                await conn.execute(select(func.count()).select_from(cache_entries).where(*where))
            ).scalar_one()
        return (await conn.execute(delete(cache_entries).where(*where))).rowcount


async def _purge_cache(key_id: UUID | None, apply: bool) -> None:
    engine = make_engine(get_settings().database_url)
    try:
        n = await purge_cache(engine, key_id, apply)
    finally:
        await engine.dispose()
    scope = f"key {key_id}" if key_id else "all keys"
    print(f"{'deleted' if apply else 'dry run: would delete'} {n} cache entr(ies) for {scope}")
    if not apply:
        print("re-run with --apply to delete")


async def _purge_refusals() -> None:
    engine = make_engine(get_settings().database_url)
    try:
        n = await purge_refusals(engine)
    finally:
        await engine.dispose()
    print(f"purged {n} cached refusal(s)")


async def _reset_demo() -> None:
    from redis.asyncio import Redis

    settings = get_settings()
    engine, redis = make_engine(settings.database_url), Redis.from_url(settings.redis_url)
    try:
        n = await reset_demo(engine, redis)
    finally:
        await redis.aclose()
        await engine.dispose()
    print(f"{DEMO_TEAM}: month counter cleared, {n} usage_daily row(s) deleted")


async def _set_allowlist(team: str, aliases: list[str]) -> None:
    engine = make_engine(get_settings().database_url)
    try:
        n = await set_allowlist(engine, team, aliases)
    finally:
        await engine.dispose()
    if n == 0:
        sys.exit(f"no key for team {team!r}")
    print(f"{team}: allowlist = {aliases} (auth cache expires within 30 s)")


def _hash_password() -> None:
    password = getpass.getpass("Admin password: ")
    if not password:
        sys.exit("password must not be empty")
    print(PasswordHash.recommended().hash(password))


_PAIRS = [
    (
        "a1/a2 paraphrase",
        "How do I reset my password on the dashboard?",
        "What are the steps to reset my dashboard password?",
    ),
    (
        "b1/b2 paraphrase",
        "What is the refund policy for annual plans?",
        "If I bought an annual plan, can I get my money back?",
    ),
    (
        "a1/a3 near-miss",
        "How do I reset my password on the dashboard?",
        "How do I reset my two-factor authentication on the dashboard?",
    ),
    (
        "a1/unrelated",
        "How do I reset my password on the dashboard?",
        "Compare TCP and UDP for game servers.",
    ),
]
_MODELS = ["BAAI/bge-small-en-v1.5", "sentence-transformers/all-MiniLM-L6-v2"]


async def _measure_cache() -> None:
    import math

    from app.cache.embedder import Embedder

    lines = []
    for model in _MODELS:
        emb = Embedder(model)
        lines.append(f"== {model}")
        scores = {}
        for label, a, b in _PAIRS:
            va, vb = await emb.embed_many([a, b])
            dot = sum(x * y for x, y in zip(va, vb, strict=True))
            norm = math.sqrt(sum(x * x for x in va)) * math.sqrt(sum(y * y for y in vb))
            scores[label] = dot / norm
            lines.append(f"  {label}: {scores[label]:.4f}")
        low = min(scores["a1/a2 paraphrase"], scores["b1/b2 paraphrase"])
        high = max(scores["a1/a3 near-miss"], scores["a1/unrelated"])
        lines.append(
            f"  gap = min(paraphrase) {low:.4f} - max(near-miss, unrelated) {high:.4f} = {low - high:.4f}"
        )
    print(chr(10).join(lines))


async def _eval_routing(path: str) -> None:
    import json
    import statistics
    from pathlib import Path

    from app.cache.embedder import Embedder
    from app.main import DATA_DIR
    from app.router.classify import build_classifier

    embedder = Embedder(timeout_s=10)
    await embedder.warm_up()
    classifier = await build_classifier(embedder, DATA_DIR / "router_examples.jsonl")
    rows = [
        json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    median = statistics.median(len(r["prompt"]) for r in rows)
    cases, correct, baseline = [], 0, 0
    for r in rows:
        route = await classifier.classify(r["prompt"])
        correct += route.tier == r["expected_tier"]
        baseline += ("smart" if len(r["prompt"]) > median else "fast") == r["expected_tier"]
        cases.append(
            {
                "id": r["id"],
                "expected": r["expected_tier"],
                "actual": route.tier,
                "reason": route.reason,
            }
        )
    print(
        json.dumps(
            {
                "total": len(rows),
                "correct": correct,
                "accuracy": correct / len(rows),
                "baseline_length_accuracy": baseline / len(rows),
                "cases": cases,
            },
            indent=2,
        )
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "seed", help="insert starter tenants and model prices (never overwrites existing rows)"
    )
    sub.add_parser("hash-password", help="print an argon2 hash for ADMIN_PASSWORD_HASH")
    ev = sub.add_parser("eval-routing", help="score the auto router on a labelled jsonl file")
    ev.add_argument("path", nargs="?", default=None)
    sub.add_parser("measure-cache", help="print cosine scores for the cache calibration pairs")
    sub.add_parser("reset-demo", help="re-arm the budget-demo key (clear its month spend)")
    sub.add_parser("purge-refusals", help="delete cached refusal replies from the semantic cache")
    pc = sub.add_parser("purge-cache", help="delete cache entries (dry run unless --apply)")
    pc.add_argument("--all", action="store_true", required=True, help="every entry (required)")
    pc.add_argument("--key", type=UUID, default=None, help="limit to one virtual key id")
    pc.add_argument("--apply", action="store_true", help="actually delete")
    sa = sub.add_parser(
        "set-allowlist", help="replace a team's model allowlist: set-allowlist <team> <alias>..."
    )
    sa.add_argument("team")
    sa.add_argument("aliases", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "seed":
        asyncio.run(_seed())
    elif args.command == "eval-routing":
        asyncio.run(_eval_routing(args.path or str(DATA_DIR / "routing_eval.jsonl")))
    elif args.command == "reset-demo":
        asyncio.run(_reset_demo())
    elif args.command == "purge-refusals":
        asyncio.run(_purge_refusals())
    elif args.command == "purge-cache":
        asyncio.run(_purge_cache(args.key, args.apply))
    elif args.command == "set-allowlist":
        asyncio.run(_set_allowlist(args.team, args.aliases))
    elif args.command == "measure-cache":
        asyncio.run(_measure_cache())
    else:
        _hash_password()


if __name__ == "__main__":
    main()
