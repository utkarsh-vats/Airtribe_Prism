import asyncio
import logging

from fastembed import TextEmbedding

log = logging.getLogger("prism.cache.embedder")

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
EMBED_TIMEOUT_S = 0.05


class Embedder:
    """fastembed behind a threadpool; returns None instead of raising (cache is skippable)."""

    def __init__(self, model_name: str = DEFAULT_MODEL, timeout_s: float = EMBED_TIMEOUT_S) -> None:
        self.model_name = model_name
        self._timeout_s = timeout_s
        self._model: TextEmbedding | None = None
        self.ready = False

    def _load(self) -> None:
        self._model = TextEmbedding(model_name=self.model_name)
        list(self._model.embed(["warm-up"]))

    async def warm_up(self) -> None:
        try:
            await asyncio.to_thread(self._load)
            self.ready = True
        except Exception:
            log.exception("embedder warm-up failed; cache disabled")

    def _embed_sync(self, texts: list[str]) -> list[list[float]]:
        assert self._model is not None
        return [v.tolist() for v in self._model.embed(texts)]

    async def embed(self, text: str) -> list[float] | None:
        """One vector, or None if not warm, timed out or failed (50 ms budget)."""
        if not self.ready:
            return None
        try:
            vecs = await asyncio.wait_for(
                asyncio.to_thread(self._embed_sync, [text]), self._timeout_s
            )
        except Exception:  # noqa: BLE001  (any embed failure => skip cache)
            return None
        return vecs[0]

    async def embed_many(self, texts: list[str]) -> list[list[float]]:
        """Untimed batch embed for offline measurement."""
        if self._model is None:
            await asyncio.to_thread(self._load)
        return await asyncio.to_thread(self._embed_sync, texts)
