"""Allowlist what reaches the client: OpenAI-schema fields only, `model` = our alias.

Providers (OpenRouter in particular) add fields such as usage.cost, `provider` and
native_finish_reason. Billing reads the raw upstream usage before this runs; clients only
ever see the sanitised copy.
"""

from typing import Any

_TOP = ("object", "created", "system_fingerprint")
_CHOICE = ("index", "finish_reason", "logprobs")
_PAYLOAD = ("role", "content", "tool_calls", "function_call", "refusal")  # message and delta
_USAGE = ("prompt_tokens", "completion_tokens", "total_tokens")
_USAGE_DETAILS = {
    "prompt_tokens_details": "cached_tokens",
    "completion_tokens_details": "reasoning_tokens",
}


def _pick(src: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: src[k] for k in keys if k in src}


def _usage(usage: Any) -> Any:
    if not isinstance(usage, dict):
        return usage
    out = _pick(usage, _USAGE)
    for field, inner in _USAGE_DETAILS.items():
        details = usage.get(field)
        if isinstance(details, dict) and inner in details:
            out[field] = {inner: details[inner]}
    return out


def _choice(choice: Any) -> Any:
    if not isinstance(choice, dict):
        return choice
    out = _pick(choice, _CHOICE)
    for field in ("message", "delta"):
        if isinstance(choice.get(field), dict):
            out[field] = _pick(choice[field], _PAYLOAD)
    return out


def sanitize(body: dict[str, Any], model: str, response_id: str) -> dict[str, Any]:
    """A non-stream body or a stream chunk (same shape rules).

    `model` and `id` are ours (alias, `chatcmpl-<request_id>`): the upstream values would name the
    provider.
    """
    out = {"id": response_id, **_pick(body, _TOP)}
    out["model"] = model
    if isinstance(body.get("choices"), list):
        out["choices"] = [_choice(c) for c in body["choices"]]
    if "usage" in body:
        out["usage"] = _usage(body["usage"])
    return out
