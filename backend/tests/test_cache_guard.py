from app.cache.guard import effective_threshold, guard_hash, is_cacheable, sys_hash
from app.providers.base import ChatRequest


def _req(text: str = "How do I reset my password?", **extra: object) -> ChatRequest:
    return ChatRequest("fast", [{"role": "user", "content": text}], dict(extra))


def test_guard_differs_on_ids() -> None:
    assert guard_hash("Refund order #123") != guard_hash("Refund order #456")


def test_guard_differs_on_hex_salt() -> None:
    assert guard_hash("use salt 9f3a1c") != guard_hash("use salt 7b2e0d")


def test_guard_equal_without_digits() -> None:
    assert guard_hash("How do I reset it?") == guard_hash("What are the steps to reset it?")


def test_guard_quoted_strings_and_case() -> None:
    assert guard_hash('rename to "Alpha"') != guard_hash('rename to "Beta"')
    assert guard_hash("Order ABC1") == guard_hash("order abc1")


def test_sys_hash_covers_system_and_earlier_turns() -> None:
    a = [{"role": "system", "content": "A"}, {"role": "user", "content": "q"}]
    b = [{"role": "system", "content": "B"}, {"role": "user", "content": "q"}]
    c = [{"role": "system", "content": "A"}, {"role": "user", "content": "other q"}]
    assert sys_hash(a) != sys_hash(b)
    assert sys_hash(a) == sys_hash(c)


def test_cacheable_rules() -> None:
    assert is_cacheable(_req(), True)
    assert not is_cacheable(_req(), False)  # req_no_cache: key disabled
    assert not is_cacheable(_req(tools=[{"type": "function"}]), True)
    assert not is_cacheable(_req(temperature=0.7), True)
    assert is_cacheable(_req(temperature=0.3), True)
    assert not is_cacheable(_req(n=2), True)
    assert not is_cacheable(_req("What is the latest status?"), True)


def test_threshold_precedence() -> None:
    assert effective_threshold("t", 0.92, {}) == 0.92
    assert effective_threshold("t", 0.92, {"*": 0.86}) == 0.86
    assert effective_threshold("t", 0.92, {"*": 0.86, "t": 0.9}) == 0.9


def test_content_parts_use_text_only() -> None:
    from app.cache.guard import is_cacheable, last_user_text
    from app.providers.base import ChatRequest

    parts = [
        {"type": "text", "text": "What is in order #123?"},
        {"type": "image_url", "image_url": {"url": "https://x/y.png"}},
    ]
    msgs = [{"role": "user", "content": parts}]
    assert last_user_text(msgs) == "What is in order #123?"
    assert not is_cacheable(ChatRequest("fast", msgs, {}), True)
    assert is_cacheable(
        ChatRequest("fast", [{"role": "user", "content": "What is in order #123?"}], {}), True
    )
