# Prism: LLM Gateway & Semantic Cache — Design One-Pager

**Author:** Utkarsh Vats · **Program:** Airtribe AI-First SWE Capstone · **Date:** 2 Dec 2026 · **Status:** for sign-off

**What it is:** an OpenAI-compatible gateway between apps and model providers. Every request is authenticated, rate-limited, budget-checked, routed (by alias, or by an AI difficulty classifier for `auto`), served from a per-tenant semantic cache when possible, streamed without buffering, failed over on provider errors, and metered to the token and the nano-dollar.

## Architecture

```
 Ops Console (Next.js, Vercel) ──JWT──▶ /admin/*  ┐
 Client apps (OpenAI SDKs) ──Bearer vkey──▶ /v1/* ├─ Gateway (FastAPI, async, stateless, N replicas)
                                                  │   ├─ Redis 8: key cache, RPM limiter, budget counters, usage stream
                                                  │   ├─ Postgres 18 + pgvector: keys, prices, cache vectors, logs, rollups
                                                  │   └─ Provider adapters (httpx pool) ─▶ alpha / beta mocks, OpenRouter
                                                  └─ Usage worker: Redis Stream ─▶ batched inserts + daily rollups
```

**Hot path, in this order:** auth → body validation → allowlist → **rate limit** → `auto` classify → **cache lookup** → **budget check** → provider call (retry/failover) → settle cost → emit usage event.
- The rate limit runs *before* the cache, so cache hits count toward RPM. The load test counts every 2xx response.
- The budget check runs *after* a cache miss, because a cache hit costs $0 and is still served.
- Logging and rollups run *off* the hot path: one `XADD` to a Redis Stream, then the worker batch-inserts into Postgres.
- **Gateway overhead budget:** ≤ 15 ms p99, excluding provider time. That is ~4 Redis round-trips plus one local embedding (~5–10 ms, computed once and shared by the router and the cache).

## Key decisions

| Area | Decision | Why |
|---|---|---|
| Stack | Python 3.14, FastAPI, Pydantic v2, uvicorn (uvloop), httpx, SQLAlchemy 2 async + asyncpg, Alembic, redis-py asyncio, uv, Next.js + TanStack Query | Async I/O suits thousands of long-lived streams. Current, maintained libraries only, with lockfile and dependency audit in CI. |
| Money | `Decimal` in code, `NUMERIC(20,9)` in Postgres. Only the live Redis budget counter holds the same value scaled to whole **nano-USD** for atomic `INCRBY`. Each request's cost is rounded **once** (half-even, 9 dp) and that one value goes to Redis, the log row and the header | Redis has no decimal type, and `INCRBYFLOAT` drifts. A Postgres row-lock counter per request would contend on hot keys. Rounding once keeps totals reconciled exactly. |
| Keys | Store SHA-256 of the key plus a display prefix; lookup cached in Redis/LRU (TTL 30 s) | Keys are high-entropy, so a fast hash is safe and slow hashes would cap RPS. Seed keys are hashed on load. |
| Rate limit | Exact **sliding-window log** (Redis ZSET + Lua script, atomic) | No window-boundary bursts and no read-then-write race. Zero over-admission across replicas. |
| Budget | Admit if `spent < budget`; settle actual cost after the call with `INCRBY`. Overshoot is bounded by the cost of requests already in flight | The budget-demo key works as specified (first request passes, second gets `budget_exceeded`). Streams may overshoot by their own cost, which the brief allows. |
| Cost | `prompt × in_price + completion × out_price`, computed only from the provider's `usage` field; per-model price history kept | Never trusts client-declared token counts. |
| Routing | Aliases map to a primary plus an ordered fallback chain. Retry policy: 3 attempts, 200 ms × 2 backoff with jitter. `down`/`429` → next provider immediately; `5xx`/timeout → one retry, then fail over | Total deadline 10 s, so a client never hangs. |
| Timeouts | connect 1 s · first byte 2 s · stream idle 5 s · total 30 s | With the slow-alpha drill (3 s latency) the first-byte timeout fires and beta serves the request. |
| Failover vs streaming | Failover happens **only before the first byte**. A mid-stream failure sends an SSE error event and closes; outputs are never spliced. Partial tokens are logged as `stream_aborted` | Response headers (`provider`/`fallback`) must be final before streaming starts. |
| `auto` router | **Local** bge-small embedding (ONNX) plus engineered signals (proof/design/compare/estimate/debug verbs; "lookup over given context" → fast), scored by a small classifier trained on **my own** ~150 labelled prompts. The 20 eval prompts are never used for training | No extra LLM hop, so no doubled latency. Beats length-only; the reason is logged per request (`smart: score 0.82, signal=proof`). |
| Semantic cache | Scoped **in the query** by `(key_id, alias, system_prompt_hash, identifier_guard)`, then cosine similarity ≥ the key's threshold via a pgvector HNSW index. The guard is a hash of the numbers, IDs and hex strings in the prompt, which must match exactly | Paraphrases hit. `order #123` never returns the answer for `#456`, and a re-salted smoke/load prompt never false-hits. No cross-tenant leaks by construction. |
| Cache rules | Embed the last user message; cache only `200` responses with `temperature ≤ 0.3`, no `tools`, and no time-sensitive markers ("current", "now", "status"); TTL 24 h. A hit returns `usage` all zeros and costs $0. A streaming hit is replayed as SSE chunks followed by `[DONE]` | Accounting from response bodies equals the usage API. |

## APIs

| Endpoint | Purpose |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible, stream or non-stream. Headers: `x-prism-provider`, `-cache`, `-fallback`, `-cost-usd` (non-stream), plus `x-prism-request-id` and `x-prism-route` |
| `GET /v1/models` · `GET /health` · `GET /ready` | SDK compatibility; liveness; readiness (checks Postgres and Redis) |
| `POST /admin/auth/login` | Admin JWT for the console |
| `GET /admin/usage?key&from&to` | Spend, tokens, requests, cache hits (from daily rollups) |
| `GET /admin/logs?key&status&cursor&limit` | Request log, newest first, keyset pagination on UUIDv7 |
| `GET /admin/cache/stats` · `GET /admin/providers/health` | Hit rate per key; error rate and p95 per provider |
| `POST/PATCH /admin/keys` *(good-to-have)* | Create, rotate and disable virtual keys |

**Errors** use the OpenAI shape `{"error":{"message","type","code"}}`: `authentication_error` 401 · `model_not_allowed` 403 · `not_found_error` 404 · `rate_limit_exceeded` 429 + `Retry-After` · `budget_exceeded` 402 · `upstream_error` 502 · `invalid_request_error` 400.

## Data model (Postgres 18)

- `virtual_keys`: id UUIDv7, key_hash UNIQUE, prefix, team, budget_usd NUMERIC, rpm, tpm, allowlist text[], cache_enabled, cache_threshold, status, created_at
- `model_prices`: model, input_per_1m, output_per_1m, effective_from (history-safe) · `providers` / `aliases`: loaded from config; provider secrets come from env only
- `request_logs`: **range-partitioned by month**, UUIDv7 PK, key_id *nullable* plus `key_fingerprint` (for rejected unknown keys, never the raw key), requested_model, provider, model, status, tokens, cost_usd NUMERIC(20,9), cache, fallback, retries, route_reason, latency_ms, created_at · index `(key_id, created_at DESC)`
- `usage_daily`: PK (key_id, day, model): requests, tokens, cost, cache_hits. Upserted by the worker; this is what the usage API reads
- `cache_entries`: key_id, alias, sys_hash, guard_hash, embedding vector(384) HNSW, response jsonb, hit_count, expires_at

## Scale & reliability

- **Capacity:** at 1,000 RPS with ~8 s average streams there are ~8k concurrent connections, which is ~4 async replicas. The gateway is stateless, so it scales horizontally; Redis holds all shared state.
- **Log volume:** ~86M log rows/day at that rate, handled by monthly partitions, 30-day raw retention, rollups kept, and batched inserts (~10 batches of 100 rows per second).
- **Limits of v1:** single Redis (add Redis Cluster at 10×), local embedding on CPU (dedicated embedding service at 10×), Postgres log writes (move logs to ClickHouse at 100×).
- **Graceful shutdown:** drain in-flight streams, then flush the usage stream.

## Verification & deployment

- **Tests:** pytest + CI service containers. Covers cost math, limiter concurrency (100 parallel requests → exactly N admitted), allowlist, cache scoping and identifier guard, router, and failover against the mocks.
- **Required runs:** `smoke_test.py` all PASS; `load_test.py` zero over-admission with totals reconciled to `/admin/usage`; `prism eval routing` prints accuracy and per-case reasons.
- **Deploy:** Docker Compose on the home server (gateway, worker, Postgres+pgvector, Redis, 2 mocks) behind a Cloudflare Tunnel, with `X-Accel-Buffering: no` so SSE isn't buffered. Console on Vercel. OpenRouter adapter (Airtribe credits) as an optional third provider.


- llm gateway - auth layer -> check allowlist -> rate limiter -> (single inst.) - in mem counter | (multi inst.) - redis