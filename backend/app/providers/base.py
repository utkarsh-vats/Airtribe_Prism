from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class ErrorKind(StrEnum):
    DOWN = "down"
    RATE_LIMITED = "rate_limited"
    TRANSIENT = "transient"
    TIMEOUT = "timeout"
    CLIENT = "client"


class ProviderError(Exception):
    """Adapter-level failure. The message is ours, never the upstream body."""

    def __init__(self, kind: ErrorKind, status: int | None, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True)
class ChatRequest:
    model: str
    messages: list[dict[str, Any]]
    # Remaining OpenAI body fields (temperature, max_tokens, ...), passed through.
    extra: dict[str, Any] = field(default_factory=dict)
    # Reasoning spec for reasoning aliases, e.g. {"effort": "low"} or {"max_tokens": 384}: the
    # client's own value, else the alias default. The adapter picks the wire format (or drops it).
    reasoning: dict[str, Any] | None = None
    request_id: str | None = None  # for the adapter's upstream_reasoning log line


@dataclass(frozen=True)
class ChatResponse:
    body: dict[str, Any]
    usage: Usage | None


@dataclass(frozen=True)
class ChatChunk:
    data: dict[str, Any]
    usage: Usage | None = None


class ProviderAdapter(Protocol):
    name: str

    async def complete(self, req: ChatRequest) -> ChatResponse: ...

    def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]: ...

    async def aclose(self) -> None: ...
