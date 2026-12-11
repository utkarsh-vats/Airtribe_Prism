"""Measure per-chunk arrival times of a streaming chat completion (stdlib only; perf_counter = monotonic, high resolution on Windows).

Usage: PRISM_KEY=... python scripts/stream_timing.py BASE_URL [model] [prompt]
"""

import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request


def main() -> int:
    key = os.environ.get("PRISM_KEY")
    if not key:
        print("PRISM_KEY is not set", file=sys.stderr)
        return 2
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
    model = sys.argv[2] if len(sys.argv) > 2 else "fast"
    prompt = sys.argv[3] if len(sys.argv) > 3 else "Explain caching in one paragraph."
    req = urllib.request.Request(
        f"{base}/v1/chat/completions",
        data=json.dumps(
            {"model": model, "stream": True, "messages": [{"role": "user", "content": prompt}]}
        ).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "prism-stream-timing/1.0",  # urllib default UA is blocked by Cloudflare (403)
        },
    )
    t0 = time.perf_counter()
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read(200).decode('utf-8', 'replace')}")
        return 1
    print(f"POST {base}/v1/chat/completions model={model} -> HTTP {resp.status}")
    for k, v in resp.headers.items():
        if k.lower().startswith("x-prism-"):
            print(f"  {k}: {v}")
    print(f"{'ms':>9} {'gap_ms':>8}  line")
    marks: list[float] = []
    prev = t0
    for raw in resp:  # one SSE line per iteration; the response is unbuffered for us
        now = time.perf_counter()
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line.startswith("data:"):
            continue
        marks.append(now)
        print(f"{(now - t0) * 1000:9.1f} {(now - prev) * 1000:8.1f}  {line[:70]}")
        prev = now
    if not marks:
        print("no data lines")
        return 1
    gaps = [(b - a) * 1000 for a, b in zip(marks, marks[1:], strict=False)]
    print(
        f"\nchunks={len(marks)} first_chunk_ms={(marks[0] - t0) * 1000:.1f} "
        f"median_gap_ms={statistics.median(gaps) if gaps else 0:.1f} "
        f"max_gap_ms={max(gaps) if gaps else 0:.1f} total_ms={(marks[-1] - t0) * 1000:.1f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
