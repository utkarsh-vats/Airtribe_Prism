"""Spike S2a: can fastembed load BAAI/bge-small-en-v1.5 on this Python, and how fast is it?"""

import sys
import time

from fastembed import TextEmbedding

MODEL = "BAAI/bge-small-en-v1.5"
TEXT = "What is the capital of France?"


def main() -> None:
    print(f"python={sys.version.split()[0]} model={MODEL}")
    t0 = time.perf_counter()
    model = TextEmbedding(model_name=MODEL)
    print(f"load_ms={(time.perf_counter() - t0) * 1000:.0f}")

    t0 = time.perf_counter()
    vec = next(iter(model.embed([TEXT])))
    first_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    next(iter(model.embed([TEXT])))
    warm_ms = (time.perf_counter() - t0) * 1000
    print(f"dim={len(vec)} first_ms={first_ms:.1f} warm_ms={warm_ms:.1f}")


if __name__ == "__main__":
    main()
