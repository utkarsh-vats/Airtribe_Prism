# Prism

An LLM gateway: one OpenAI-compatible endpoint in front of several providers, with virtual keys, rate limits, budgets, failover, streaming, a semantic cache, a difficulty router, refusal escalation and an ops console. (Marketing name: Kulya; the wire contract stays `x-prism-*` headers and `prism-sk-*` keys.)

- **Console:** https://prism.obtuse.in (admin login; the Playground takes a virtual key you type)
- **API:** https://api-prism.obtuse.in (`/health`, `/v1/chat/completions`, `/v1/models`, `/admin/*`). Dev environment: https://api-prism-dev.obtuse.in. No keys are published here; create one in the console (Overview, Create key).

Documents: [`docs/DESIGN.md`](docs/DESIGN.md) (the design, numbered sections) · [`docs/DEPLOY.md`](docs/DEPLOY.md) (home server, tunnel, Vercel) · [`docs/demo-script.md`](docs/demo-script.md) (the demo, with commands) · [`reports/verification.md`](reports/verification.md) (generated evidence) · [`docs/one-pager.md`](docs/one-pager.md) · [demo video](docs/demo/demo.mp4) (about 8 min, captioned and narrated).

## Quickstart (mocks, no API keys)

```bash
cp .env.example .env
docker compose up -d --build            # postgres, redis, two mock providers, gateway (migrates + seeds)
curl -s http://127.0.0.1:8080/health
curl -s http://127.0.0.1:8080/v1/chat/completions \
  -H "Authorization: Bearer prism-sk-search-1a2b3c" -H "Content-Type: application/json" \
  -d '{"model":"fast","messages":[{"role":"user","content":"hello"}]}'
bash backend/scripts/verify.sh          # regenerates reports/verification.md
```

Without Docker for the gateway: `docker compose up -d postgres redis mock-alpha mock-beta`, then in `backend/`: `uv run alembic upgrade head && uv run python -m app.cli seed && uv run uvicorn app.main:app --port 8080`.

The seed keys (`prism-sk-search-1a2b3c`, `-research-`, `-free-`, `-budget-demo-`) come from the public starter pack: treat them as public. They are also seeded in production (the seed runs on every start), so the demo can use the fixed-limit `free` (rpm 10) and `budget-demo` keys; anyone can use them, so disable the `playground` key in prod and use console-created keys for everything else (see [Operations](#operations)).

## Overview

Request path (the order is part of the design, DESIGN §5):

```
validate body → auth → allowlist → rate limit → [auto: classify]
  → cache lookup → budget check → executor (retry / failover) → stream or return
  → settle cost → [fast + refusal reply: escalate to smart] → one usage event
```

What it does:

| Area | Behaviour |
|---|---|
| API | `POST /v1/chat/completions` (OpenAI wire format), `GET /v1/models`, `GET /health`. Header contract on every response: `x-prism-provider`, `x-prism-cache`, `x-prism-fallback`, `x-prism-request-id`, `x-prism-cost-usd` (non-stream), `x-prism-route` (auto), `x-prism-escalated` (when escalated), `x-prism-cache-store` (misses: `stored`, `skipped:<reason>`, `deferred` for streams), `x-prism-max-tokens-adjusted` (only when a reasoning alias's output floor raised `max_tokens`). |
| Keys | Virtual keys (sha256 stored, raw shown once), model allowlist, RPM limit, monthly USD budget; each rejection has its own error (`401`, `403 model_not_allowed`, `429 rate_limit_exceeded` + `Retry-After`, `402 budget_exceeded`). |
| Providers | Adapters behind `app/providers/`. Mock alpha/beta, OpenRouter and Gemini direct are all configuration (`backend/data/gateway.json`), not code. Aliases: `fast`, `smart`, `auto`, `live`, plus the named `hermes`, `daedalus`, `thoth`, `athena`, `argus`. |
| Reliability | Retry with exponential backoff, failover down an ordered chain, per-provider timeouts, 10 s failover deadline. |
| Streaming | SSE relay, usage read from the final chunk, cost settled after the stream. |
| Reasoning aliases | Per-alias `reasoning` config: a default `effort` or a direct `budget_tokens` (exclusive), and a `max_tokens` floor (budget + `min_output_tokens`) so reasoning models still return visible text. Client `reasoning_effort`/`reasoning` is validated (bad → 400) and translated per provider, also on failover. `athena`: budget 384, floor 1408. `upstream_reasoning` is logged at INFO. |
| Response hygiene | Every response (non-stream, stream chunks, cache replays) is allowlisted to OpenAI-schema fields; `model` is the alias that answered (`smart` after an escalation, also on cache hits) and `id` is ours (`chatcmpl-<request id>`), never the upstream's; upstream cost/provider fields are dropped. The only cost clients see is `x-prism-cost-usd`. |
| Cache | Hits return the stored `finish_reason`. Per-key semantic cache (pgvector, `bge-small-en-v1.5`), identifier guard, system-prompt scoping, per-key on/off and threshold. One shared store check (stop, one choice, no tool calls, not a refusal) for stream and non-stream; skips are logged with a reason. |
| `auto` | kNN over the same embedding + regex signals; no second LLM call. |
| Latency | Every usage event records `latency_ms`; streams also record `ttft_ms` (first content chunk), cache hits included. Indexed by `(resolved_model, created_at)` for percentile queries. |
| Escalation | A refusing `fast` reply is retried on `smart`, both attempts billed. |
| Money | `Decimal`, rounded once, Redis counters in integer nano-USD; billed = provider cost + margin. |
| Console | Next.js: Overview (usage, budget gauges, spend by day, provider health, create/disable key), Logs, Playground. |

## Architecture

```
 client ──► Cloudflare Tunnel ──► gateway (FastAPI, uvicorn) ──► mock alpha / mock beta / OpenRouter / Gemini
                                     │   │      │
                          Postgres 18 ┘   │      └─ fastembed (ONNX, CPU)
                          (pgvector: keys, request_logs,   Redis: rate limiter (Lua), budget counters,
                           usage_daily, prices, cache)     auth cache, provider-health window
 console (Next.js on Vercel) ─ server-side route handlers ─► /admin/*   ·   Playground ─► gateway directly
```

- Logging is off the request path: one `asyncio.Queue`, flushed every 250 ms or 200 events in one transaction (`request_logs` insert + `usage_daily` upsert); flushed on shutdown.
- Redis holds the hot state (limiter, budget, auth cache, health), Postgres the durable state. Because state is in Redis, several gateway instances share limits and budgets (see Brief coverage).
- Layout and module responsibilities: DESIGN §3.

## Configuration and environment variables

Behaviour lives in `backend/data/gateway.json` (providers, aliases, retry, failover deadline, `pricing` margin, `degradation` thresholds, cache threshold override, request limits), prices in `backend/data/model_pricing.json` (each with a `_source` note), tenants in `backend/data/seed_keys.json` + `seed_playground.json`. Config load fails fast on an unknown provider or a model without a price.

Environment (placeholders only in `.env.example`; `.env` is never committed):

| Variable | Meaning |
|---|---|
| `DATABASE_URL`, `REDIS_URL` | Postgres (asyncpg) and Redis. Compose overrides them to service names. |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH` | Single admin. Hash from `cli hash-password`; **single-quote it in `.env`** (Compose interpolates `$`). Empty hash disables admin login (503). |
| `JWT_SECRET` | Random value (empty or `change-me` disables admin login). |
| `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | Optional. A provider without its key is skipped; chains fall through to the next target. |
| `ALPHA_API_KEY`, `BETA_API_KEY` | Mock providers (any string). |
| `CONSOLE_ORIGIN` | Comma-separated allowed browser origins for CORS (exact origins; `*` is dropped). |
| `GATEWAY_CONFIG` | Optional path override for `gateway.json`. |
| `PRISM_GATEWAY_PORT`, `PRISM_PG_PORT`, `PRISM_REDIS_PORT`, `PRISM_ALPHA_PORT`, `PRISM_BETA_PORT` | Host ports (all bound to 127.0.0.1) so several environments can share a host. |
| Console: `PRISM_API_URL`, `NEXT_PUBLIC_GATEWAY_URL` | Backend for admin calls (server-side) and the public gateway URL used by the Playground. The only `NEXT_PUBLIC_` variable; no secret. |

After editing `.env`, run `docker compose up -d gateway` (a plain restart does not reload it). `model_pricing.json` and `gateway.json` are baked into the image: rebuild with `docker compose up -d --build gateway`. Deployment details: `docs/DEPLOY.md`.

## API reference

Data plane (`Authorization: Bearer prism-sk-...`):

| Endpoint | Notes |
|---|---|
| `POST /v1/chat/completions` | `model` is an alias. `stream: true` for SSE. Unknown alias 404, not allowlisted 403, `max_tokens` above the alias ceiling 400, body over 256 KiB 413. |
| `GET /v1/models` | Aliases the key may use. |
| `GET /health` | Liveness. |

Admin (`POST /admin/auth/login` → JWT, 30 min; then `Authorization: Bearer <jwt>`):

| Endpoint | Notes |
|---|---|
| `GET /admin/usage?key_id=&from=&to=` | Totals: requests, tokens, `billed_usd`, `provider_cost_usd`, `margin_usd`, `cache_hits`, `rejections`. |
| `GET /admin/usage/daily?key_id=&from=&to=` | Per-day rows. |
| `GET /admin/logs?key_id=&status=&limit=&cursor=` | Newest first, keyset pagination; includes `escalated`, `route_reason`. |
| `GET /admin/keys` · `POST /admin/keys` · `PATCH /admin/keys/{id}` | List with month spend and remaining budget; create (raw key returned once; 409 duplicate team); enable/disable (effective on the next request). |
| `GET /admin/aliases` | Configured alias names. |
| `GET /admin/providers/health` | Per-provider attempts, error rate, p95 and healthy/degraded over a 60 s window. |
| `GET /admin/cache/stats` | Cache entries and total hits. |

**Deviation from the brief:** admin endpoints filter by `key_id` (the key's UUID), not `?key=<raw key>`. The admin plane never handles raw virtual keys, and a `?key=` parameter is rejected with 400 rather than silently widened to all keys. Get ids from `GET /admin/keys`.

Errors use the OpenAI envelope `{"error": {"message", "type", "code"}}`. Upstream error bodies and keys are never forwarded. Full contract: DESIGN §12.

## Design decisions

### Request-path order
Limiter before the cache (a hit is still a request, so the load test counts every 2xx); budget check after the cache (a hit costs $0 and is served even when the budget is exhausted); classify before the cache (the cache is scoped by the *resolved* alias); exactly one usage event per exit, including every rejection. Redis down fails closed with 503.

### Routing and failover
Executor table (DESIGN §8): `DOWN`, `RATE_LIMITED`, `TIMEOUT` → next target at once; `TRANSIENT` → one retry after `200 ms × 2^n ± 20%` then next; `CLIENT` 4xx → stop and return a sanitised 400. At most 3 attempts inside a 10 s deadline, then 502. No circuit breaker, so a restored primary gets traffic immediately (drill: alpha down → beta in 0.09 s with `x-prism-fallback: true`; slow 3 s → beta in 2.05 s; flaky 0.3 → 10/10 × 200; restored → alpha, `reports/drills.txt`). Streaming commits headers after the first chunk, so failover is possible until then; a mid-stream failure emits an error event and `[DONE]` (`stream_aborted`). The gateway always asks upstream for `include_usage` and drops the usage-only chunk unless the client asked for it; `stream_options.include_usage` must be a real boolean (anything else, e.g. `"false"`, is a 400 before any lookup or upstream call).

`auto` classifies the instruction (last sentence of the last user message plus its first 300 characters), score = 0.6 × kNN(k=5, 61 self-written examples) + 0.4 × regex signals, `smart` at ≥ 0.5; signals only if the embedder is down. Every decision is logged with its reason. Eval on `routing_eval.jsonl`: 19/20 = 0.95 versus 0.60 for a length rule (`reports/routing_eval.json`). The signal patterns were written after I had seen 3 eval prompts, so treat 0.95 as optimistic.

Escalation: a `fast` reply that starts with a refusal ("I'm sorry, but I can't…", "I can't help…", …) is retried once on `smart` if the key allows `smart`, the budget has room and `smart` answers. Both attempts are billed; the log row is `escalated=true` with `route_reason` "`<auto reason>` → escalated: refusal". Otherwise the refusal is returned unchanged. Refusals are never cached; the escalated answer is.

### Cache scoping, identifier guard and thresholds
Lookup runs in SQL and is scoped by key, resolved alias, a hash of the system prompt and earlier turns, and the identifier guard hash; expired rows never match. The guard hashes digit-bearing tokens and quoted strings in the last user message, so "Refund order #123" never hits "Refund order #456" even though they embed almost identically. A key's own threshold applies, except that `cache_threshold_overrides` in `gateway.json` currently replaces it. Cacheable only for 200 non-empty replies with no tools, temperature ≤ 0.3, `n` ≤ 1 and no time-sensitive words; messages with non-text parts are never cached.

Thresholds were measured, not guessed (`reports/cache_thresholds.txt`): `bge-small` separates paraphrases from near-misses by +0.021 where MiniLM was −0.056 (inverted). The seeded thresholds (0.92 / 0.85) fail on bge (a paraphrase pair scores 0.869; a near-miss scores 0.849), so one override of 0.859 (the midpoint of the gap) is used. The margin to the nearest near-miss is only ~0.01.

### Budgets and money (billed = provider cost + margin)
Cost is computed from provider-reported token usage only. `provider_cost = tokens × price / 1e6` and `billed = provider_cost × (1 + markup)` (default 10%, per-provider override), each rounded once to 9 decimals (half-even) from the exact value. The billed value goes to the log row, `usage_daily`, the Redis counter (integer nano-USD, `INCRBY`) and `x-prism-cost-usd`; the provider cost is stored beside it and only appears on admin endpoints. Admission is `spent < budget`; overshoot is bounded by in-flight requests, each capped by the alias's `max_tokens` ceiling (enforced). The counter is seeded from `usage_daily` on first use. An escalated request settles each attempt separately (rounded per attempt) and sums them; the counter equals the log total (tested). Cache hits cost 0.

### Other
- The tenant is billed list price + margin for the *serving* model, even when a free fallback served the request.
- Provider adapters are one OpenAI-compatible class; adding a provider is a JSON entry plus prices.

## Operations

```bash
cd backend
uv run python -m app.cli seed                              # insert-only (never overwrites existing rows)
uv run python -m app.cli hash-password                     # prints an argon2 hash for ADMIN_PASSWORD_HASH
uv run python -m app.cli set-allowlist <team> <alias>...   # replace a team's allowlist (existing DBs)
uv run python -m app.cli reset-demo                        # re-arm the budget-demo key (clears this month's spend counter)
uv run python -m app.cli purge-refusals                    # delete cached refusal replies
uv run python -m app.cli purge-cache --all [--key <id>]    # dry run: count cache entries; add --apply to delete
uv run python -m app.cli eval-routing                      # routing accuracy as JSON
uv run python -m app.cli measure-cache                     # cosine scores for the calibration pairs
bash scripts/verify.sh                                     # regenerates reports/verification.md
```

- `reset-demo` keeps `request_logs`, so log counts and usage totals can differ afterwards.
- Fresh deploys get the playground allowlist from seed data; existing databases need `set-allowlist`.
- Production: the seeded keys are public and live. Disable the seeded `playground` key (Overview > Disable, or `PATCH /admin/keys/{id}`) and use a console-created key. The `free` and `budget-demo` keys stay on purpose for demo steps 6-7 (their limits are the point: rpm 10, a tiny budget); `search` is used for the smoke test.
- Model prices are static config. Promotional prices (`gemini-3.7-flash`) must be updated when the promotion ends, or it will under-bill.
- `/admin` is reachable through the tunnel and protected by JWT only.

## Brief coverage

Honest status against the brief's Must Have, Good To Have and Stretch lists.

| # | Item | Status | Evidence / note |
|---|---|---|---|
| **Must** | | | |
| M1 | Load provided data (prices, seed tenants, config) | Done | `backend/data/`; seed keys and alias names preserved; extra `playground` tenant documented |
| M2 | Unified chat API over ≥ 2 providers + header contract | Done | 2 mocks + OpenRouter + Gemini; smoke test 18/18 |
| M3 | Streaming pass-through, usage recorded | Done | `reports/streaming.txt`, `streaming_public.txt` (caveat: first ~6 chunks arrive together at ~1.1 s over the tunnel, then ~20 ms apart) |
| M4 | Virtual keys, allowlist, RPM, monthly budget, distinct errors | Done | tests; `reports/load_test.txt` (0 over-admission) |
| M5 | Aliases, retries with backoff, failover | Done | `reports/drills.txt` |
| M6 | `auto` router + one-command eval + logged decisions | Done | 0.95 vs 0.60 baseline (optimistic, see above) |
| M7 | Per-key semantic cache, scoped, configurable | Done | `reports/cache_thresholds.txt`; thin margin; the console hit rate is hits / all requests (rejections included), so it is understated |
| M8 | Metering, request log for every request, usage API, concurrency-safe | Done | exact reconciliation in `reports/load_test.txt` |
| M9 | Console, smoke test, load test, routing eval, automated tests | Done | `reports/verification.md` |
| **Good To Have** | | | |
| G1 | Response-quality escalation | Done (non-stream only) | `tests/test_escalation.py`, `reports/escalation.txt`; refusal detection is a small regex on the reply start; only "garbage" detection is missing |
| G2 | Guardrails (injection / PII) | Missing | |
| G3 | Degradation-based failover + provider-health endpoint | Partial | health endpoint and console panel done; routing does **not** react to health |
| G4 | Tokens-per-minute limits | Missing | `tpm` column exists, unused |
| G5 | Key management: create, rotate, disable | Partial | create and disable done (API + console); **rotate missing** |
| G6 | Usage by model and by day, charts | Partial | by day done (`/admin/usage/daily`, spend-by-day chart); a by-model breakdown is stored (`usage_daily` has a model column) but not exposed |
| G7 | Real embedding model, per-key thresholds/TTLs, SSE replay | Partial | real model and per-key threshold done (currently overridden globally); TTL fixed at 24 h; a cache hit on a stream is replayed as 4-word chunks with no delay (not paced) |
| G8 | Fuller observability | Partial | request log, usage by day, provider health panel; no latency percentiles dashboard, no routing-decision breakdown |
| **Stretch** | | | |
| S1 | Distributed rate limiting and budgets via Redis | Done | Lua limiter (atomic), Redis nano-USD counters seeded from Postgres; the load test is run against one instance, so multi-instance is by construction, not measured |
| S2 | Weighted / least-latency routing | Missing | |
| S3 | Protocol translation (e.g. Anthropic Messages) | Missing | |
| S4 | Cost anomaly detection + webhooks | Missing | |
| S5 | Organizations with shared budgets | Missing | |

## Limitations

- **Reasoning aliases**: the cache key ignores reasoning settings and `max_tokens`, so a high-effort request can be served a cached low-effort answer; Gemini direct has no token-budget equivalent here, so a budget is dropped there (only effort is sent). Not yet checked against live OpenRouter.
- **Sanitising gaps**: extras nested inside `tool_calls` items still pass through. An `auto` request that hits a cached escalated answer reports `model: smart` but `x-prism-route: fast`.
- **Escalation is non-stream only**: once the first bytes are sent a stream cannot be retried. Refusal detection is a regex on the start of the reply.
- **Per-model rollups**: for an escalated request the summed cost is filed under the `smart` model in per-model rollups (totals are correct).
- **Stream health** counts one outcome per stream, at the first chunk; a stream that fails later is not counted as an error.
- Streamed cache misses are stored once the client has received the whole reply (`finish_reason: stop`, no tool calls, not a refusal; never after an abort or disconnect), using the same check as non-stream, so truncated (`length`) replies are never cached; stream misses report `x-prism-cache-store: deferred`, the skip reason is only logged. A hit on a stream is replayed as 4-word chunks with no artificial delay, and refusal escalation stays non-stream.
- **Cache threshold margin ~0.01** between the paraphrases and the nearest near-miss; the global override replaces per-key thresholds. HNSW is filtered after the vector search, so with many tenants a hit can be missed.
- **Prices are static**, from provider/OpenRouter pages as of 2026-12-09 (a secondary source for some). Promotional prices will under-bill after they end. `anthropic/claude-haiku-5.5` has the same price as `gpt-6-luna` as supplied; worth re-checking.
- **Gemini free tier may return 429** under load (the executor fails over to the mock) and may use requests to improve Google's products: use a paid key in production.
- **`/admin` is protected by JWT only** (reachable through the tunnel); Cloudflare Access would add a second layer.
- Fallback chain `openrouter → gemini direct (only if the key is set) → mock alpha-small`: when the free mock serves, the tenant is still billed list price of the serving model.
- A hard crash loses up to 250 ms of log rows (the budget counters in Redis are unaffected).
- The console is covered by lint, build and API checks, not automated UI tests (see Screenshots for the manual view).
- Other known gaps: a 413 emits no usage event; `reset-demo` keeps `request_logs`; `upstream_ms` for a stream is time to first chunk; `ttft_ms` counts text content only (a tool-call-only stream has none) and is stamped when the gateway emits the chunk; no latency-percentile view yet, only the stored data.

## Future work

- Users and sign-up, organizations with shared budgets.
- Billing through usage events (SubLedger): the usage event is already one row per request with billed and provider cost.
- Running Lodestar on Prism as its gateway.
- Guardrails (injection, PII), key rotation, tokens-per-minute limits, anomaly alerts.
- Health-driven routing (weighted / least-latency), Anthropic protocol translation.
- Redis Streams + a separate usage worker; log partitioning; Prometheus/OpenTelemetry.
- Escalation for streams (buffer the first tokens), paced SSE cache replay, per-key cache TTL.

## Demo video

[`docs/demo/demo.mp4`](docs/demo/demo.mp4) (about 8 minutes, captions and offline neural voice-over (Piper, en_US-lessac-medium)) walks through the brief against the local stack: health, the console, the Playground (miss, streaming, cache hit, paraphrase), `auto` routing, escalation, budget and rate limits, failover, logs, key management, the verification numbers, and the deployed console and API. The commands behind it are in [`docs/demo-script.md`](docs/demo-script.md).

## Screenshots

**Overview**: usage, budget gauges, provider health.
![Overview](docs/screenshots/overview.png)

**Keys**: create, disable, limits and budgets.
![Keys](docs/screenshots/keys.png)

**Logs**: recent requests with filters.
![Logs](docs/screenshots/logs.png)

**Playground**: streaming with the `x-prism-*` response headers.
![Playground](docs/screenshots/playground.png)

**Playground, request sent**: response and headers after a send.
![Playground request sent](docs/screenshots/playground_request_sent.png)

**Playground, cache hit**: a repeated prompt served from the semantic cache.
![Playground cache hit](docs/screenshots/playground_cache_hit_response.png)

**Playground, non-streaming**: the same request with streaming off.
![Playground non-streaming response](docs/screenshots/playground_off_stream_response.png)

**Playground, provider failover**: a request served by the fallback provider.
![Playground provider failover](docs/screenshots/playground_provider_failover.png)

## Notes on Kulya

Kulya is the product name used in the write-up. In code and on the wire the gateway stays Prism: `x-prism-*` response headers and `prism-sk-*` keys.
