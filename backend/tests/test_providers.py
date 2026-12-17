import json

import httpx
import pytest
import respx

from app.config import ProviderConfig, Timeouts
from app.providers.base import ChatRequest, ErrorKind, ProviderError
from app.providers.openai_compatible import OpenAICompatibleAdapter

URL = "http://prov.test/v1/chat/completions"
REQ = ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}], extra={"temperature": 0})


def _adapter(idle: float = 5) -> OpenAICompatibleAdapter:
    cfg = ProviderConfig(
        name="p",
        adapter="openai_compatible",
        base_url="http://prov.test/v1",
        api_key_env="X",
        timeouts=Timeouts(connect=1, first_byte=2, idle=idle, total=30),
    )
    return OpenAICompatibleAdapter(cfg, "k")


OK_BODY = {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 4}}


@respx.mock
async def test_complete_ok() -> None:
    route = respx.post(URL).respond(200, json=OK_BODY)
    resp = await _adapter().complete(REQ)
    assert resp.usage is not None and (resp.usage.prompt_tokens, resp.usage.completion_tokens) == (
        3,
        4,
    )
    sent = json.loads(route.calls[0].request.content)
    assert sent["temperature"] == 0 and sent["stream"] is False and "stream_options" not in sent
    assert route.calls[0].request.headers["authorization"] == "Bearer k"


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (503, ErrorKind.DOWN),
        (404, ErrorKind.DOWN),
        (429, ErrorKind.RATE_LIMITED),
        (500, ErrorKind.TRANSIENT),
        (502, ErrorKind.TRANSIENT),
        (400, ErrorKind.CLIENT),
        (422, ErrorKind.CLIENT),
    ],
)
@respx.mock
async def test_status_mapping(status: int, kind: ErrorKind) -> None:
    respx.post(URL).respond(status, json={"error": {"message": "secret upstream text"}})
    with pytest.raises(ProviderError) as ei:
        await _adapter().complete(REQ)
    assert ei.value.kind is kind and ei.value.status == status
    assert "secret" not in ei.value.message


@respx.mock
async def test_malformed_json_is_transient() -> None:
    respx.post(URL).respond(200, content=b"not json")
    with pytest.raises(ProviderError) as ei:
        await _adapter().complete(REQ)
    assert ei.value.kind is ErrorKind.TRANSIENT


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (httpx.ConnectTimeout("t"), ErrorKind.TIMEOUT),
        (httpx.ReadTimeout("t"), ErrorKind.TIMEOUT),
        (httpx.ConnectError("refused"), ErrorKind.DOWN),
    ],
)
@respx.mock
async def test_transport_errors(exc: Exception, kind: ErrorKind) -> None:
    respx.post(URL).mock(side_effect=exc)
    with pytest.raises(ProviderError) as ei:
        await _adapter().complete(REQ)
    assert ei.value.kind is kind


def _sse(*events: dict | str) -> bytes:
    lines = [e if isinstance(e, str) else json.dumps(e) for e in events]
    return "".join(f"data: {line}\n\n" for line in lines).encode()


@respx.mock
async def test_stream_chunks_then_usage() -> None:
    body = _sse(
        {"choices": [{"delta": {"content": "a"}}]},
        {"choices": [{"delta": {"content": "b"}}]},
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}},
        "[DONE]",
    )
    route = respx.post(URL).respond(
        200, content=body, headers={"content-type": "text/event-stream"}
    )
    chunks = [c async for c in _adapter().stream(REQ)]
    assert len(chunks) == 3
    assert chunks[0].usage is None
    assert chunks[-1].usage is not None and chunks[-1].usage.prompt_tokens == 7
    sent = json.loads(route.calls[0].request.content)
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}


@respx.mock
async def test_stream_error_status_and_malformed() -> None:
    respx.post(URL).respond(503)
    with pytest.raises(ProviderError) as ei:
        [c async for c in _adapter().stream(REQ)]
    assert ei.value.kind is ErrorKind.DOWN

    respx.post(URL).respond(200, content=_sse("{oops"))
    with pytest.raises(ProviderError) as ei2:
        [c async for c in _adapter().stream(REQ)]
    assert ei2.value.kind is ErrorKind.TRANSIENT


def _registry_cfg(extra_provider: dict | None = None):
    from app.config import load_config
    from app.metering.pricing import load_prices
    from tests.test_config import DATA

    cfg = load_config(DATA / "gateway.json", load_prices(DATA / "model_pricing.json"))
    if extra_provider is not None:
        cfg = cfg.model_copy(
            update={"providers": [*cfg.providers, ProviderConfig.model_validate(extra_provider)]}
        )
    return cfg


def test_registry_skips_optional_without_key(tmp_path, monkeypatch) -> None:
    from app.providers.registry import build_providers

    for name in ("GEMINI_API_KEY", "ALPHA_API_KEY", "BETA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("ALPHA_API_KEY=a\nBETA_API_KEY=b\n")
    assert set(build_providers(_registry_cfg(), env)) == {"alpha", "beta"}
    env.write_text("ALPHA_API_KEY=a\nBETA_API_KEY=b\nGEMINI_API_KEY=g\n")
    assert set(build_providers(_registry_cfg(), env)) == {"alpha", "beta", "gemini"}


def test_registry_resolves_undeclared_env_var(tmp_path, monkeypatch) -> None:
    from app.providers.registry import build_providers, resolve_key

    extra = {
        "name": "extra",
        "adapter": "openai_compatible",
        "base_url": "http://x.test/v1",
        "api_key_env": "TEST_PROVIDER_KEY",
        "timeouts": {"connect": 1, "first_byte": 1, "idle": 1, "total": 5},
    }
    monkeypatch.setenv("ALPHA_API_KEY", "a")
    monkeypatch.setenv("BETA_API_KEY", "b")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("TEST_PROVIDER_KEY=from-file\n")
    assert resolve_key("TEST_PROVIDER_KEY", env) == "from-file"
    assert "extra" in build_providers(_registry_cfg(extra), env)
    monkeypatch.setenv("TEST_PROVIDER_KEY", "from-environ")  # environ wins over the file
    assert resolve_key("TEST_PROVIDER_KEY", env) == "from-environ"
    with pytest.raises(ValueError):  # required provider, key nowhere
        monkeypatch.delenv("TEST_PROVIDER_KEY")
        build_providers(_registry_cfg(extra), tmp_path / "missing.env")


class _SlowBody(httpx.AsyncByteStream):
    def __init__(self, parts: list[tuple[float, bytes]]) -> None:
        self.parts = parts

    async def __aiter__(self):
        import asyncio

        for delay, data in self.parts:
            await asyncio.sleep(delay)
            yield data


def _slow(parts: list[tuple[float, bytes]]) -> httpx.Response:
    return httpx.Response(200, stream=_SlowBody(parts))


def _timeouts_adapter(first_byte: float, idle: float) -> OpenAICompatibleAdapter:
    cfg = ProviderConfig(
        name="p",
        adapter="openai_compatible",
        base_url="http://prov.test/v1",
        api_key_env="X",
        timeouts=Timeouts(connect=1, first_byte=first_byte, idle=idle, total=30),
    )
    return OpenAICompatibleAdapter(cfg, "k")


@respx.mock
async def test_stream_first_byte_timeout() -> None:
    respx.post(URL).mock(return_value=_slow([(0.5, _sse({"a": 1}))]))
    with pytest.raises(ProviderError) as ei:
        [c async for c in _timeouts_adapter(0.05, 5).stream(REQ)]
    assert ei.value.kind is ErrorKind.TIMEOUT


@respx.mock
async def test_stream_idle_timeout_is_not_first_byte() -> None:
    # Gap between chunks (0.2s) exceeds first_byte (0.05s) but not idle (5s): must succeed.
    respx.post(URL).mock(
        return_value=_slow([(0.0, _sse({"a": 1})), (0.2, _sse({"a": 2}, "[DONE]"))])
    )
    chunks = [c async for c in _timeouts_adapter(0.05, 5).stream(REQ)]
    assert [c.data for c in chunks] == [{"a": 1}, {"a": 2}]


@respx.mock
async def test_stream_idle_timeout() -> None:
    respx.post(URL).mock(return_value=_slow([(0.0, _sse({"a": 1})), (0.5, _sse({"a": 2}))]))
    got = []
    with pytest.raises(ProviderError) as ei:
        async for c in _timeouts_adapter(1, 0.05).stream(REQ):
            got.append(c)
    assert ei.value.kind is ErrorKind.TIMEOUT and len(got) == 1


def _payload(name: str, reasoning: dict | None, **extra: object) -> dict:
    adapter = OpenAICompatibleAdapter.__new__(OpenAICompatibleAdapter)
    adapter.name = name
    req = ChatRequest("m", [], dict(extra), reasoning=reasoning, request_id="rid-1")
    return adapter._payload(req, False)


def test_reasoning_wire_format_per_provider() -> None:
    assert _payload("openrouter", {"effort": "low"})["reasoning"] == {"effort": "low"}
    assert _payload("openrouter", {"max_tokens": 384})["reasoning"] == {"max_tokens": 384}
    assert _payload("gemini", {"effort": "low"})["reasoning_effort"] == "low"
    for spec in ({"effort": "low"}, {"max_tokens": 384}):  # failover to a provider without it
        other = _payload("alpha", spec)
        assert "reasoning" not in other and "reasoning_effort" not in other
    gemini_budget = _payload("gemini", {"max_tokens": 384})  # no budget equivalent: dropped
    assert "reasoning" not in gemini_budget and "reasoning_effort" not in gemini_budget
    assert "reasoning" not in _payload("openrouter", None)


def test_upstream_reasoning_is_logged_without_message_content() -> None:
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        _payload("openrouter", {"max_tokens": 384}, max_tokens=1408)
    (line,) = [e for e in logs if e["event"] == "upstream_reasoning"]
    assert line["log_level"] == "info"
    assert (line["request_id"], line["provider"]) == ("rid-1", "openrouter")
    assert line["reasoning"] == {"max_tokens": 384} and line["max_tokens"] == 1408
    assert "messages" not in line and "content" not in line
    with capture_logs() as logs:
        _payload("openrouter", None)
    assert not [e for e in logs if e["event"] == "upstream_reasoning"]


@respx.mock
@pytest.mark.parametrize(
    "bad",
    [
        {"error": {"message": "upstream exploded", "code": 500}},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "error"}]},
    ],
)
async def test_stream_in_band_error_chunk_raises_provider_error(bad: dict) -> None:
    ok = {"choices": [{"delta": {"content": "a"}}]}
    respx.post(URL).respond(200, content=_sse(ok, bad, "[DONE]"))
    got = []
    with pytest.raises(ProviderError) as ei:
        async for c in _adapter().stream(REQ):
            got.append(c)
    assert len(got) == 1 and ei.value.kind is ErrorKind.TRANSIENT
    assert "exploded" not in str(ei.value)  # the upstream message is not forwarded


@respx.mock
@pytest.mark.parametrize(
    "bad",
    [
        {"error": {"message": "upstream exploded", "code": 500}},
        {"choices": [{"index": 0, "message": {}, "finish_reason": "error"}]},
        {"id": "x"},  # no choices at all
    ],
)
async def test_complete_in_band_error_is_a_transient_failure(bad: dict) -> None:
    respx.post(URL).respond(200, json=bad)
    with pytest.raises(ProviderError) as ei:
        await _adapter().complete(REQ)
    assert ei.value.kind is ErrorKind.TRANSIENT and "exploded" not in str(ei.value)


@respx.mock
async def test_benign_error_fields_are_not_errors() -> None:
    chunk = {"error": None, "choices": [{"delta": {"content": "a"}, "finish_reason": None}]}
    respx.post(URL).respond(200, content=_sse(chunk, {"error": {}, "choices": []}, "[DONE]"))
    assert len([c async for c in _adapter().stream(REQ)]) == 2
