from typing import Any

from app.gateway.escalation import is_refusal


def store_skip_reason(body: dict[str, Any]) -> str | None:
    """Why a completed response must not enter the cache, or None when it may.

    The one check shared by the non-stream and stream store paths (the stream path rebuilds a
    non-stream-shaped body from its tally first).
    """
    choices = body.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return "multi_choice"
    choice = choices[0]
    message = choice.get("message")
    if isinstance(message, dict) and (message.get("tool_calls") or message.get("function_call")):
        return "tool_calls"
    finish = choice.get("finish_reason")
    if finish == "length":
        return "finish_length"
    if finish != "stop":
        return "finish_other"
    if is_refusal(body):
        return "refusal"
    return None
