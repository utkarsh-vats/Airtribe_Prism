import hashlib
import json
import re
from typing import Any

from app.providers.base import ChatRequest

_ID_TOKEN = re.compile(r"\b\w*\d\w*\b")
_QUOTED = re.compile(r"\"([^\"]*)\"|'([^']*)'")
_TIME_WORDS = re.compile(
    r"\b(current|currently|now|today|latest|status|right now)\b", re.IGNORECASE
)
MAX_CACHEABLE_TEMPERATURE = 0.3


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = (p.get("text") for p in content if isinstance(p, dict) and p.get("type") == "text")
        return " ".join(t for t in parts if isinstance(t, str) and t)
    return ""


def _has_non_text(content: Any) -> bool:
    return isinstance(content, list) and any(
        not isinstance(p, dict) or p.get("type") != "text" for p in content
    )


def last_user_text(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return _text(m.get("content"))
    return ""


def guard_hash(text: str) -> str:
    """sha256 of digit-bearing tokens + quoted strings (lower-cased, sorted, de-duplicated)."""
    found = set(_ID_TOKEN.findall(text.lower()))
    for a, b in _QUOTED.findall(text.lower()):
        found.add(a or b)
    return hashlib.sha256("\n".join(sorted(found)).encode()).hexdigest()


def sys_hash(messages: list[dict[str, Any]]) -> str:
    """sha256 of system messages and every turn before the last user message."""
    idx = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    prior = [m for i, m in enumerate(messages) if m.get("role") == "system" or i < idx]
    return hashlib.sha256(json.dumps(prior, sort_keys=True).encode()).hexdigest()


def is_cacheable(req: ChatRequest, cache_enabled: bool) -> bool:
    if not cache_enabled or req.extra.get("tools"):
        return False
    temp = req.extra.get("temperature")
    if temp is not None and temp > MAX_CACHEABLE_TEMPERATURE:
        return False
    if req.extra.get("n") not in (None, 1):
        return False
    if any(
        _has_non_text(m.get("content")) for m in req.messages
    ):  # the text alone doesn't identify it
        return False
    text = last_user_text(req.messages)
    return bool(text) and not _TIME_WORDS.search(text)


def effective_threshold(
    team: str, key_threshold: float | None, overrides: dict[str, float]
) -> float | None:
    """Per-team override, then "*", then the key's own seeded threshold."""
    return overrides.get(team, overrides.get("*", key_threshold))
