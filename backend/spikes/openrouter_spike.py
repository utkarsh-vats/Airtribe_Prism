"""Spike S17: OpenRouter (model id as argv[1], e.g. google/gemini-x), non-stream and stream with usage."""

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

BASE_URL = "https://openrouter.ai/api/v1"
MODEL = sys.argv[1] if len(sys.argv) > 1 else ""
BODY = {"model": MODEL, "messages": [{"role": "user", "content": "Say hello in five words."}]}


async def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.providers.registry import resolve_key

    key = resolve_key("OPENROUTER_API_KEY")
    if not key or not MODEL:
        print("usage: openrouter_spike.py <model-id>, with OPENROUTER_API_KEY set")
        return
    token = key
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=BASE_URL, headers=headers, timeout=30) as client:
        resp = await client.post("/chat/completions", json=BODY)
        print(f"non-stream status={resp.status_code} usage={resp.json().get('usage')}")

        body = {**BODY, "stream": True, "stream_options": {"include_usage": True}}
        chunks, usage, first = 0, None, None
        t0 = time.perf_counter()
        async with client.stream("POST", "/chat/completions", json=body) as r:
            print(f"stream status={r.status_code}")
            async for line in r.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunks += 1
                first = first if first is not None else time.perf_counter() - t0
                usage = json.loads(line[6:]).get("usage") or usage
        ttfc = f"{first * 1000:.0f}ms" if first is not None else "n/a"
        print(f"stream chunks={chunks} ttfc={ttfc} usage={usage or 'no usage'}")


if __name__ == "__main__":
    asyncio.run(main())
