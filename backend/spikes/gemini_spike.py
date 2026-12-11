"""Spike S2b: Gemini OpenAI-compatible endpoint, non-stream and stream with usage."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
MODEL = "gemini-3.5-flash-lite"
BODY = {"model": MODEL, "messages": [{"role": "user", "content": "Say hello in five words."}]}


async def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.settings import get_settings

    key = get_settings().gemini_api_key or os.environ.get("GEMINI_API_KEY")
    if not key:
        print("S2b pending: GEMINI_API_KEY not set")
        return
    token = key if isinstance(key, str) else key.get_secret_value()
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
