from dataclasses import dataclass
from pathlib import Path

from app.cache.embedder import Embedder
from app.router.knn import Knn, load_examples
from app.router.signals import extract_instruction, signal_score

SMART_THRESHOLD = 0.5


@dataclass(frozen=True)
class Route:
    tier: str  # "fast" | "smart"
    score: float
    reason: str


class Classifier:
    """score = 0.6 * knn_p_smart + 0.4 * signals; signals only when the embedder is down."""

    def __init__(self, embedder: Embedder, knn: Knn) -> None:
        self._embedder = embedder
        self._knn = knn

    async def classify(self, text: str) -> Route:
        instruction = extract_instruction(text)
        signals, names = signal_score(instruction)
        vector = await self._embedder.embed(instruction)
        if vector is None:
            score, knn_part = signals, "n/a"
        else:
            knn = self._knn.p_smart(vector)
            score, knn_part = 0.6 * knn + 0.4 * signals, f"{knn:.2f}"
        tier = "smart" if score >= SMART_THRESHOLD else "fast"
        reason = f"{tier}: score={score:.2f} knn={knn_part} signals=[{','.join(names)}]"
        return Route(tier, score, reason)


async def build_classifier(embedder: Embedder, examples_path: Path) -> Classifier:
    """Embed the seed examples (by instruction, like queries) once at startup."""
    examples = load_examples(examples_path)
    vectors = await embedder.embed_many([extract_instruction(e.prompt) for e in examples])
    return Classifier(embedder, Knn(examples, vectors))
