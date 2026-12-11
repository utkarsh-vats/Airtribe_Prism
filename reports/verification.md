# Verification report

Generated 2026-12-11T11:35:05Z by `backend/scripts/verify.sh` against http://127.0.0.1:8080 (commit 150b926, working tree dirty).

| Check | Result | Detail |
|---|---|---|
| Dependency policy (uv.lock frozen, no legacy libs) | PASS | see section 1 |
| ruff | PASS | All checks passed! |
| pytest (real Postgres + Redis) | PASS | 160 passed in 32.47s |
| smoke test | PASS | 18 passed, 0 warnings, 0 failed |
| load test (0 over-admission) | PASS | Over-admission check OK: 10 accepted <= limit 10. |
| routing eval (>= 0.80) | PASS | auto 0.95 vs length baseline 0.60 (19/20) |

## 1. Dependency policy
```
uv.lock present
no forbidden direct dependency in pyproject.toml
no forbidden import in app/
35:      - run: uv sync --frozen
Resolved 68 packages in 2ms
```
## 2. ruff / pytest
```
All checks passed!
........................................................................ [ 90%]
................                                                         [100%]
160 passed in 32.47s
```
## 3. Smoke test
```

[1] Non-streaming completion + header contract
  PASS  returns 200  (got 200)
  PASS  body has choices and usage
  PASS  header x-prism-provider present  (alpha)
  PASS  header x-prism-cache present  (miss)
  PASS  header x-prism-cost-usd present  (0.00001617)
  PASS  first request is a cache miss  (miss)

[2] Streaming
  PASS  returns 200  (got 200)
  PASS  content-type is text/event-stream  (text/event-stream; charset=utf-8)
  PASS  received multiple SSE chunks  (24 data lines)
  PASS  stream ends with [DONE]

[3] Auth
  PASS  invalid key rejected with 401/403  (got 401)

[4] Unknown model
  PASS  unknown model rejected with 4xx  (got 403)
  PASS  error body explains the problem  ({'error': {'message': "This key is not allowed to use the model 'no-such-model-x)

[5] Semantic cache: exact repeat
  PASS  identical repeat is a cache hit  (hit)

[6] Semantic cache: paraphrases (each pair soft; at least one pair must hit)
  PASS  pair A paraphrase is a cache hit  (hit)
  PASS  pair B paraphrase is a cache hit  (hit)
  PASS  matching is semantic, not exact-only (at least one pair hit)

[7] Semantic cache: unrelated prompt
  PASS  unrelated prompt is a cache miss  (miss)

==================================================
  18 passed, 0 warnings, 0 failed
```
## 4. Load test
```
Bursting 30 requests at concurrency 10 ...

Burst finished in 0.5s
  accepted (200):      10
  rate limited (429):  20
  latency avg/p95 ms:  406 / 469

Client-side accounting totals - compare with your usage API for this key:
  accepted requests:   10
  prompt tokens:       120
  completion tokens:   262
  sum of cost headers: 0.000193 USD (10 of 10 had a numeric header)

Over-admission check OK: 10 accepted <= limit 10.
```
## 5. Routing eval
```
{
  "total": 20,
  "correct": 19,
  "accuracy": 0.95,
  "baseline_length_accuracy": 0.6
}
```

## 6. Additional evidence (appended by hand; `verify.sh` does not generate these sections)

**Refusal escalation** (`reports/escalation.txt`, live, 2026-12-11): a `fast` prompt with `[refuse]` is answered by the `smart` model with `x-prism-escalated: true` and a summed cost; with `auto` the route header becomes `smart`; the repeat is served from the cache at cost 0; a normal prompt is not escalated. Tests: `backend/tests/test_escalation.py` (billing of both attempts, smart not allowed, budget exhausted, smart down, streams pass through, `auto` route/reason, `upstream_ms` sum, Redis budget counter == billed sum == log cost) and `backend/tests/test_cache.py` (refusals not cached, escalated answer cached, `purge-refusals`). All included in the 160 passed above.

**Provider health** (`GET /admin/providers/health`, console Overview panel): `backend/tests/test_health.py` covers snapshot math, the 50% / p95 5000 ms thresholds including the boundary, window expiry, one record per executor attempt, 4xx not counted as a failure, and endpoint + auth. Included in the 160 passed above. Display only; routing does not use it.

**Streaming over the public tunnel** (`reports/streaming_public.txt`, `scripts/stream_timing.py`): 21 chunks, first chunk at 1116.7 ms, median gap 17.9 ms, max gap 27.0 ms, total 1401.2 ms, timestamps monotonic. Caveat: the first ~6 chunks arrive together (within 0.3 ms) at ~1.1 s, then ~20 ms apart, so a small initial burst exists (likely tunnel/TCP flush rather than gateway buffering; one sample). Local run: median 20.4 ms (`reports/streaming.txt`).

**Other evidence files:** `reports/load_test.txt` (reconciled, billed = provider × 1.10), `reports/drills.txt` (failover), `reports/cache_thresholds.txt`, `reports/routing_eval.json`, `reports/real_providers.txt`, `reports/named_aliases.txt`, `reports/smoke_container.txt`.
