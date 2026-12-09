# Verification report

Generated 2026-12-09T10:10:16Z by `backend/scripts/verify.sh` against http://127.0.0.1:8080 (commit a64a026, working tree dirty).

| Check | Result | Detail |
|---|---|---|
| Dependency policy (uv.lock frozen, no legacy libs) | PASS | see section 1 |
| ruff | PASS | All checks passed! |
| pytest (real Postgres + Redis) | PASS | 130 passed in 33.11s |
| smoke test | PASS | 18 passed, 0 warnings, 0 failed |
| load test (0 over-admission) | PASS | Over-admission check OK: 10 accepted <= limit 10. |
| routing eval (>= 0.80) | PASS | auto 0.95 vs length baseline 0.60 (19/20) |

## 1. Dependency policy
```
uv.lock present
no forbidden direct dependency in pyproject.toml
no forbidden import in app/
35:      - run: uv sync --frozen
Resolved 68 packages in 1ms
```
## 2. ruff / pytest
```
All checks passed!
........................................................................ [ 55%]
..........................................................               [100%]
130 passed in 33.11s
```
## 3. Smoke test
```

[1] Non-streaming completion + header contract
  PASS  returns 200  (got 200)
  PASS  body has choices and usage
  PASS  header x-prism-provider present  (alpha)
  PASS  header x-prism-cache present  (miss)
  PASS  header x-prism-cost-usd present  (0.00001353)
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

Burst finished in 0.4s
  accepted (200):      10
  rate limited (429):  20
  latency avg/p95 ms:  322 / 406

Client-side accounting totals - compare with your usage API for this key:
  accepted requests:   10
  prompt tokens:       120
  completion tokens:   265
  sum of cost headers: 0.000195 USD (10 of 10 had a numeric header)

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
