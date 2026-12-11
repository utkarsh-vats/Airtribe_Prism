import re
from typing import Any

# Small models refuse with a short apology; escalation only looks at the start of the reply.
_REFUSAL = re.compile(
    r"^\s*(i'?m sorry,? but i can'?t|i can'?t help|i cannot help|i'?m unable to|sorry, i can'?t)",
    re.IGNORECASE,
)

FAST_ALIAS = "fast"
SMART_ALIAS = "smart"
ESCALATION_REASON = "escalated: refusal"


def is_refusal(body: dict[str, Any]) -> bool:
    try:
        content = body["choices"][0]["message"].get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        return False
    return isinstance(content, str) and bool(_REFUSAL.match(content))
