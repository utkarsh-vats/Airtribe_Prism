import asyncio
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

from app.providers.base import ChatChunk, ChatRequest, ChatResponse, ProviderError, Usage

Step = ChatResponse | ProviderError


class FakeAdapter:
    """Scriptable adapter for tests: queue responses/errors, optional delay, no network."""

    def __init__(self, name: str = "fake", delay: float = 0.0) -> None:
        self.name = name
        self.delay = delay
        self.calls: list[ChatRequest] = []
        self._script: deque[Step] = deque()
        self._chunks: list[ChatChunk] = []
        self._abort_after: ProviderError | None = None

    def queue(self, *steps: Step) -> FakeAdapter:
        self._script.extend(steps)
        return self

    def set_stream(
        self, chunks: list[ChatChunk], abort_with: ProviderError | None = None
    ) -> FakeAdapter:
        self._chunks = chunks
        self._abort_after = abort_with
        return self

    @staticmethod
    def ok(content: str = "hi", prompt: int = 10, completion: int = 5) -> ChatResponse:
        body: dict[str, Any] = {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
            },
        }
        return ChatResponse(body=body, usage=Usage(prompt, completion))

    async def complete(self, req: ChatRequest) -> ChatResponse:
        self.calls.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        step = self._script.popleft() if self._script else self.ok()
        if isinstance(step, ProviderError):
            raise step
        return step

    async def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]:
        self.calls.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self._script and isinstance(self._script[0], ProviderError):
            raise self._script.popleft()  # type: ignore[misc]
        for chunk in self._chunks:
            yield chunk
        if self._abort_after is not None:
            raise self._abort_after

    async def aclose(self) -> None:
        return None
