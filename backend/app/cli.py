import argparse
import asyncio
import getpass
import sys

from pwdlib import PasswordHash

from app.db import make_engine
from app.seed import DATA_DIR, seed
from app.settings import get_settings


async def _seed() -> None:
    engine = make_engine(get_settings().database_url)
    try:
        await seed(engine)
    finally:
        await engine.dispose()
    print("seeded tenants and prices")


def _hash_password() -> None:
    password = getpass.getpass("Admin password: ")
    if not password:
        sys.exit("password must not be empty")
    print(PasswordHash.recommended().hash(password))


_PAIRS = [
    ("a1/a2 paraphrase", "How do I reset my password on the dashboard?",
     "What are the steps to reset my dashboard password?"),
    ("b1/b2 paraphrase", "What is the refund policy for annual plans?",
     "If I bought an annual plan, can I get my money back?"),
    ("a1/a3 near-miss", "How do I reset my password on the dashboard?",
     "How do I reset my two-factor authentication on the dashboard?"),
    ("a1/unrelated", "How do I reset my password on the dashboard?",
     "Compare TCP and UDP for game servers."),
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
        lines.append(f"  gap = min(paraphrase) {low:.4f} - max(near-miss, unrelated) {high:.4f} = {low - high:.4f}")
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
    rows = [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]
    median = statistics.median(len(r["prompt"]) for r in rows)
    cases, correct, baseline = [], 0, 0
    for r in rows:
        route = await classifier.classify(r["prompt"])
        correct += route.tier == r["expected_tier"]
        baseline += ("smart" if len(r["prompt"]) > median else "fast") == r["expected_tier"]
        cases.append({"id": r["id"], "expected": r["expected_tier"], "actual": route.tier, "reason": route.reason})
    print(json.dumps({
        "total": len(rows),
        "correct": correct,
        "accuracy": correct / len(rows),
        "baseline_length_accuracy": baseline / len(rows),
        "cases": cases,
    }, indent=2))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="upsert starter tenants and model prices")
    sub.add_parser("hash-password", help="print an argon2 hash for ADMIN_PASSWORD_HASH")
    ev = sub.add_parser("eval-routing", help="score the auto router on a labelled jsonl file")
    ev.add_argument("path", nargs="?", default=None)
    sub.add_parser("measure-cache", help="print cosine scores for the cache calibration pairs")
    args = parser.parse_args(argv)
    if args.command == "seed":
        asyncio.run(_seed())
    elif args.command == "eval-routing":
        asyncio.run(_eval_routing(args.path or str(DATA_DIR / "routing_eval.jsonl")))
    elif args.command == "measure-cache":
        asyncio.run(_measure_cache())
    else:
        _hash_password()


if __name__ == "__main__":
    main()
