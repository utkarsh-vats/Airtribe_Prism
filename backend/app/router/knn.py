import json
import math
from dataclasses import dataclass
from pathlib import Path

K = 5


@dataclass(frozen=True)
class Example:
    tier: str
    prompt: str


def load_examples(path: Path) -> list[Example]:
    rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [Example(r["tier"], r["prompt"]) for r in rows]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1.0)


class Knn:
    def __init__(self, examples: list[Example], vectors: list[list[float]]) -> None:
        self._tiers = [e.tier for e in examples]
        self._vectors = vectors

    def p_smart(self, query: list[float], k: int = K) -> float:
        """Fraction of the k nearest examples that are 'smart'."""
        ranked = sorted(
            range(len(self._vectors)), key=lambda i: cosine(query, self._vectors[i]), reverse=True
        )[:k]
        return sum(self._tiers[i] == "smart" for i in ranked) / len(ranked)
