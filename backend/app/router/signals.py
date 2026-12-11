import re

# (name, pattern, weight); smart weights push the score up, fast weights pull it down.
SMART: list[tuple[str, re.Pattern[str], float]] = [
    (
        "proof",
        re.compile(r"\b(prove|disprove|proof|show that|derive|by induction)\b", re.IGNORECASE),
        0.45,
    ),
    (
        "design",
        re.compile(r"\b(design|architect\w*|migration plan|zero-downtime)\b", re.IGNORECASE),
        0.35,
    ),
    ("compare", re.compile(r"\b(compare|trade-?offs?|versus|better to)\b", re.IGNORECASE), 0.30),
    ("estimate", re.compile(r"\bestimate\b", re.IGNORECASE), 0.35),
    (
        "why-how",
        re.compile(
            r"\b(explain (why|how)|why (does|do|might|is|would)|reason it through)\b", re.IGNORECASE
        ),
        0.30,
    ),
    (
        "debug",
        re.compile(r"\b(debug|root cause|likely causes?|race|stack trace)\b", re.IGNORECASE),
        0.35,
    ),
    ("algorithm", re.compile(r"\b(algorithm|complexity|O\([^)]*\))", re.IGNORECASE), 0.30),
    (
        "consistency",
        re.compile(r"\b(consistency|partition|consensus|raft|cap-theorem)\b", re.IGNORECASE),
        0.30,
    ),
    ("justify", re.compile(r"\b(justify|recommend\w*|argue)\b", re.IGNORECASE), 0.30),
]
FAST: list[tuple[str, re.Pattern[str], float]] = [
    ("translate", re.compile(r"\btranslate\b", re.IGNORECASE), 0.40),
    ("convert", re.compile(r"\bconvert\b", re.IGNORECASE), 0.35),
    ("define", re.compile(r"\b(define|what does .{1,30} (mean|stand for))\b", re.IGNORECASE), 0.35),
    ("capital-of", re.compile(r"\bcapital of\b", re.IGNORECASE), 0.40),
    ("extract", re.compile(r"\bextract\b", re.IGNORECASE), 0.40),
    (
        "rewrite",
        re.compile(
            r"\b(rewrite|rephrase|reword|uppercase|fix the capitalisation)\b", re.IGNORECASE
        ),
        0.40,
    ),
    (
        "lookup",
        re.compile(
            r"\b(who (is|wrote)|what is the (timestamp|plural|chemical)|what time|how many (colours|minutes))\b",
            re.IGNORECASE,
        ),
        0.30,
    ),
    (
        "one-line",
        re.compile(r"\b(one-line|one sentence|in one line|haiku|synonym)\b", re.IGNORECASE),
        0.30,
    ),
    ("divisible", re.compile(r"\bdivisible\b", re.IGNORECASE), 0.40),
]

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
LONG = 400
HEAD = 300


def extract_instruction(text: str) -> str:
    """Last sentence/question (+ the first 300 chars when the message is long)."""
    text = text.strip()
    if len(text) <= LONG:
        return text
    last = _SENTENCE_END.split(text)[-1]
    return f"{text[:HEAD]} … {last}"


def signal_score(instruction: str) -> tuple[float, list[str]]:
    """0..1 (0.5 = no signal) plus the names of the signals that fired."""
    score, names = 0.5, []
    for name, pattern, weight in SMART:
        if pattern.search(instruction):
            score += weight
            names.append(name)
    for name, pattern, weight in FAST:
        if pattern.search(instruction):
            score -= weight
            names.append(name)
    return min(1.0, max(0.0, score)), names
