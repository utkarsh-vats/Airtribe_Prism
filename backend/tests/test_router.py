from app.router.classify import Classifier
from app.router.knn import Example, Knn
from app.router.signals import extract_instruction, signal_score


class DownEmbedder:
    async def embed(self, text: str) -> list[float] | None:
        return None


class FixedEmbedder:
    def __init__(self, vector: list[float]) -> None:
        self._vector = vector

    async def embed(self, text: str) -> list[float] | None:
        return self._vector


def test_short_message_is_kept_whole() -> None:
    assert extract_instruction("  Prove it.  ") == "Prove it."


def test_long_context_reduced_to_head_and_last_question() -> None:
    text = "Background sentence. " * 60 + "Why does it fail under load?"
    out = extract_instruction(text)
    assert out.endswith("Why does it fail under load?")
    assert len(out) < 400
    assert out.startswith("Background sentence.")


def test_signals_fire_both_ways() -> None:
    smart, smart_names = signal_score("Prove that this holds")
    fast, fast_names = signal_score("Translate this into French")
    assert smart > 0.5 > fast
    assert smart_names == ["proof"] and fast_names == ["translate"]
    assert signal_score("hello there") == (0.5, [])


async def test_embedder_down_falls_back_to_signals_only() -> None:
    clf = Classifier(DownEmbedder(), Knn([], []))  # type: ignore[arg-type]
    smart = await clf.classify("Design a rate limiter and justify the trade-offs")
    fast = await clf.classify("Translate 'cat' into Spanish")
    assert (smart.tier, fast.tier) == ("smart", "fast")
    assert "knn=n/a" in smart.reason


async def test_knn_vote_drives_tier_when_signals_are_neutral() -> None:
    examples = [Example("smart", "s")] * 4 + [Example("fast", "f")]
    vectors = [[1.0, 0.0]] * 4 + [[0.0, 1.0]]
    clf = Classifier(FixedEmbedder([1.0, 0.0]), Knn(examples, vectors))  # type: ignore[arg-type]
    route = await clf.classify("hello there")
    assert route.tier == "smart" and "knn=0.80" in route.reason
