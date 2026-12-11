# Prism — DESIGN.md

LLM gateway with semantic cache. Airtribe capstone, deadline **12 Dec 2026, 23:59 IST**.
Marketing name: Kulya. Wire contract stays `x-prism-*` headers and `prism-sk-*` keys.

Sections are numbered so prompts can say "read DESIGN.md §6 only".

---

## §1 Scope

**Must (all of these ship):** OpenAI-compatible `POST /v1/chat/completions` over ≥2 providers · `x-prism-*` header contract · streaming pass-through · virtual keys + allowlist + RPM limit + monthly budget, each with a distinct error · aliases with retries and failover · `auto` difficulty router + one-command eval · per-key semantic cache · cost metering from provider usage · request log for every request incl. rejections · usage API · ops console · passes `scripts/smoke_test.py` and `scripts/load_test.py` with zero over-admission.

**Also in v1:** pluggable provider adapters (Gemini added by config only) · admin JWT login · Playground page.

**Cut (document as future work):** key CRUD APIs · provider-health endpoint · tokens-per-minute limits · per-IP auth-failure limits · concurrent-stream cap · refusal escalation · guardrails · Prometheus/OpenTelemetry · log partitioning · Redis Streams worker · paced cache replay.

## §2 Stack

Python 3.14 (fall back to 3.13 only if a required wheel is missing) · uv · FastAPI · uvicorn · Pydantic v2 + pydantic-settings · httpx (async) · SQLAlchemy 2 Core (async) + asyncpg · Alembic · pgvector (Postgres 18) · redis-py `redis.asyncio` · fastembed (`BAAI/bge-small-en-v1.5`, 384-d, ONNX, CPU) · PyJWT · pwdlib[argon2] · structlog · pytest + pytest-asyncio + respx · ruff.
Console: Next.js (current major) + TypeScript + Tailwind + TanStack Query + Recharts.

**Never use (legacy/unmaintained/CVE-prone):** `aioredis`, `python-jose`, `passlib`, `requests` in async code, `psycopg2`. Always add deps with `uv add` (latest stable), commit `uv.lock`.

## §3 Repo layout

```
prism/
  backend/
    app/
      main.py              # app factory, lifespan (pools, embedder, usage writer)
      settings.py          # env settings
      config.py            # gateway.json → validated models
      errors.py            # PrismError hierarchy → OpenAI error envelope
      money.py             # Decimal cost, rounding, nano conversion
      ids.py               # uuid7 helpers (stdlib uuid.uuid7 on 3.14)
      db.py                # engine, tables (SQLAlchemy Core)
      redis.py
      api/
        v1_chat.py  v1_models.py  health.py
        admin_auth.py  admin_usage.py  admin_logs.py  admin_cache.py  admin_keys.py
      gateway/
        pipeline.py        # orchestrates §5 request path
        auth.py  ratelimit.py  ratelimit.lua  budget.py
        executor.py        # retries, failover, timeouts (§8)
        streaming.py       # SSE pass-through (§9)
      providers/
        base.py  registry.py  openai_compatible.py  fake.py
      cache/
        embedder.py  guard.py  service.py
      router/
        signals.py  knn.py  classify.py
      metering/
        pricing.py  usage_writer.py
      cli.py               # seed, eval-routing, measure-cache
    migrations/
    data/                  # seed files from starter repo + router_examples.jsonl + gateway.json
    scripts/               # mock_provider.py, smoke_test.py, load_test.py (from starter repo, unmodified)
    tests/
    pyproject.toml  Dockerfile
  console/                 # Next.js app (§13)
  docker-compose.yml  .env.example  README.md  CLAUDE.md  DESIGN.md  project-plan.md  PRESENTATION.md
```

## §4 Configuration — `backend/data/gateway.json`

```json
{
  "providers": [
    {"name": "alpha",  "adapter": "openai_compatible", "base_url": "http://mock-alpha:9001/v1", "api_key_env": "ALPHA_API_KEY",
     "timeouts": {"connect": 1, "first_byte": 2, "idle": 5, "total": 30}},
    {"name": "beta",   "adapter": "openai_compatible", "base_url": "http://mock-beta:9002/v1",  "api_key_env": "BETA_API_KEY",
     "timeouts": {"connect": 1, "first_byte": 2, "idle": 5, "total": 30}},
    {"name": "gemini", "adapter": "openai_compatible", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "api_key_env": "GEMINI_API_KEY",
     "optional": true, "timeouts": {"connect": 2, "first_byte": 15, "idle": 10, "total": 60}}
  ],
  "model_aliases": {
    "fast":  {"primary": "alpha/alpha-small", "fallbacks": ["beta/beta-small"]},
    "smart": {"primary": "alpha/alpha-large", "fallbacks": ["beta/beta-large"]},
    "live":  {"primary": "gemini/gemini-3.5-flash-lite", "fallbacks": ["alpha/alpha-small"]},
    "auto":  {"route_by_difficulty": {"simple": "fast", "complex": "smart"}}
  },
  "retry": {"max_attempts": 3, "initial_backoff_ms": 200, "backoff_multiplier": 2, "jitter": 0.2},
  "failover_deadline_s": 10,
  "limits": {"max_body_bytes": 262144, "max_messages": 64, "max_tokens_ceiling": {"fast": 2048, "smart": 4096, "live": 2048}}
}
```

- Targets are `provider/model`. Config load **fails fast** if an alias references an unknown provider or a model missing from the price table.
- `optional: true` → provider is skipped (and aliases using it as primary fall through to fallbacks) when its key env var is unset.
- Price table = starter `model_pricing.json` + `gemini-3.5-flash-lite` (fill real prices from Google's pricing page; document the date).
- Seed tenants = starter `seed_keys.json` unchanged, **plus** one documented extra tenant `playground` / `prism-sk-playground-9x8y7z` (allowlist `fast, smart, auto, live`, cache on 0.90, budget $5, RPM 30) for the console Playground and demo.
- **Implemented deviations (S17/S17m/S17n, approved):** `live` = `openrouter/openai/gpt-6-luna` → `gemini/gemini-3.5-flash-lite` → `alpha/alpha-small`; an `openrouter` provider (optional, `OPENROUTER_API_KEY`) is added; `pricing` block `{"default_markup_pct": "10", "provider_markup_pct": {}}` (tenants are billed provider cost × (1 + pct/100), provider cost tracked separately, §7).
- **Named aliases** (config + prices only; each `openrouter/<model>` → `gemini/gemini-3.5-flash-lite` (if key set) → `alpha/alpha-small`, `max_tokens` ceiling 2048): `hermes` (qwen/qwen3.5-flash-02-23, quick answers), `daedalus` (deepseek/deepseek-v4.1-flash, code), `thoth` (anthropic/claude-haiku-5.5, documentation/writing), `athena` (google/gemini-3.7-flash, hard reasoning), `argus` (google/gemini-3.5-flash-lite, images: content arrays pass through unchanged; messages with non-text parts are never cached; router and identifier guard use the text parts only).
- The `playground` tenant's allowlist is therefore **nine aliases**: `fast, smart, auto, live, hermes, daedalus, thoth, athena, argus` (seed data for fresh deploys; existing DBs: `cli set-allowlist playground <aliases...>`).

## §5 Request path (order is part of the design)

```
validate body → auth (key → config) → allowlist → rate limit → [auto: classify]
  → cache lookup (if key cache on & request cacheable) → budget check → executor (provider call)
  → stream/return → settle cost → enqueue usage event
```
Reasons: limiter before cache (a hit is still a request; load test counts every 2xx) · budget after cache (hit costs $0) · classify before cache (cache scoped by resolved alias). Every exit — success or rejection — enqueues exactly one usage event.

## §6 Data model (Postgres 18, Alembic)

```
virtual_keys    id uuid PK (v7) · key_hash char(64) UNIQUE (sha256 hex) · key_prefix text · team text
                monthly_budget_usd numeric(20,9) · rpm int · tpm int null · allowlist text[]
                cache_enabled bool · cache_threshold numeric(4,3) null · status text ('active'|'disabled') · created_at timestamptz
model_prices    model text · input_per_1m numeric(20,9) · output_per_1m numeric(20,9) · effective_from date · PK(model, effective_from)
request_logs    id uuid PK (v7) · key_id uuid NULL (no FK) · key_fingerprint text NULL (first 12 of sha256 of presented key)
                requested_model text · resolved_provider text null · resolved_model text null · status text
                prompt_tokens int · completion_tokens int · cost_usd numeric(20,9) · cache text ('hit'|'miss'|'bypass')
                fallback bool · retries int · route_reason text null · stream bool · latency_ms int · upstream_ms int null
                error_type text null · created_at timestamptz
                INDEX (key_id, created_at DESC) · INDEX (created_at DESC)
usage_daily     key_id uuid · day date · model text ('-' for rejections/hits) · requests int · prompt_tokens bigint
                completion_tokens bigint · cost_usd numeric(20,9) · cache_hits int · rejections int · PK(key_id, day, model)
cache_entries   id uuid PK (v7) · key_id uuid · alias text · sys_hash char(64) · guard_hash char(64)
                embedding vector(384) · prompt_text text · response jsonb · served_by text · hit_count int
                created_at timestamptz · expires_at timestamptz
                HNSW (embedding vector_cosine_ops) · INDEX (key_id, alias, sys_hash, guard_hash)
```
Statuses: `ok, cache_hit, rejected_auth, rejected_allowlist, rejected_rate_limit, rejected_budget, rejected_invalid, not_found, upstream_error, stream_aborted, client_disconnected`.
Raw keys and prompt bodies are never logged (`prompt_text` exists only in the tenant's own cache row).

## §7 Money and budgets

- Cost = `prompt_tokens × input_per_1m / 1e6 + completion_tokens × output_per_1m / 1e6`, `Decimal`, tokens **only** from provider `usage`.
- Round **once**: `quantize(Decimal("0.000000001"), ROUND_HALF_EVEN)`. That value → log row, Redis counter, `x-prism-cost-usd` (plain decimal string, `0` on hits).
- Redis budget counter: `budget:{key_id}:{YYYY-MM}` (UTC) = integer nano-USD; settle with `INCRBY`; TTL 40 days. If missing, initialise with `SET NX` from `usage_daily` sum for the month.
- Admission: allow iff `spent_nano < budget_nano`. Overshoot bounded by in-flight requests, each capped by `max_tokens_ceiling`. (Budget-demo key: 1st request passes, 2nd → 402.)
- Cache hits cost 0. Failed attempts return no usage → not billed (logged as retries).
- Admin API returns money as **strings** (exact).

## §8 Executor — retries, failover, timeouts

Error kinds from adapters: `DOWN` (503, connection refused, 404 model) · `RATE_LIMITED` (429) · `TRANSIENT` (other 5xx, malformed body) · `TIMEOUT` · `CLIENT` (other 4xx).

| Kind | Action |
|---|---|
| DOWN, RATE_LIMITED, TIMEOUT | next target in chain immediately |
| TRANSIENT | retry same target once after backoff (`200ms × 2^n ± 20% jitter`), then next |
| CLIENT | stop; return `400 invalid_request_error` (upstream message sanitised) |

- At most `retry.max_attempts` (3) attempts total per request; whole loop bounded by `failover_deadline_s` (10 s). Exhausted → `502 upstream_error`.
- `fallback = true` when the serving target is not the chain's primary. `retries` = attempts − 1.
- No circuit breaker in v1 (must-have: restored primary gets traffic immediately).
- httpx: one `AsyncClient` per provider, pooled; per-provider timeouts from config.

## §9 Streaming

- Upstream request adds `stream_options: {"include_usage": true}`.
- Executor opens the stream and waits for the **first chunk** (within `first_byte`) before committing response headers, so failover is possible only until then and headers (`provider`, `cache`, `fallback`, `request-id`) are final.
- Chunks are forwarded unchanged as they arrive (async generator). Idle timeout between chunks = `idle`.
- Mid-stream upstream failure → emit `data: {"error": {...upstream_error...}}` then `data: [DONE]`, close; status `stream_aborted`; no splicing.
- Usage read from the final chunk → settle cost after the stream ends. No `x-prism-cost-usd` on streams.
- Client disconnect → cancel upstream; status `client_disconnected`; billed only if usage was received.
- Response headers: `Cache-Control: no-cache`, `X-Accel-Buffering: no`.

## §10 Semantic cache

- **Cacheable iff:** key `cache_enabled` · no `tools` · `temperature` absent or ≤ 0.3 · `n` absent or 1 · last user message has no time-sensitive word (`current|currently|now|today|latest|status|right now`). Else `x-prism-cache: miss` and no store.
- **Lookup scope (all in SQL `WHERE`):** `key_id`, resolved `alias`, `sys_hash` (sha256 of system messages + all earlier turns), `guard_hash`, `expires_at > now()`; then `ORDER BY embedding <=> :q LIMIT 1`; hit iff `1 - distance ≥ threshold` (key's).
- **Identifier guard:** tokens in the last user message that contain a digit (`\b\w*\d\w*\b`, incl. `#123`, hex salts) + quoted strings, lower-cased, sorted, de-duplicated, sha256. Different IDs ⇒ different guard ⇒ no hit.
- **Embedding:** last user message, fastembed in a threadpool; computed once per request and shared with the router. Embed failure/timeout (50 ms budget after warm-up) ⇒ skip cache.
- **Store:** only 200, non-empty responses; TTL 24 h; `response` = assistant message + `served_by`.
- **Serve hit:** OpenAI-shaped body with `usage` all zeros; headers `x-prism-cache: hit`, `x-prism-provider: <served_by>`, `x-prism-fallback: false`, `x-prism-cost-usd: 0`. Streaming hit = one content chunk + final chunk + `[DONE]`.
- **Threshold calibration:** `cli measure-cache` prints cosine scores for a1/a2, b1/b2, a1/a3, a1/unrelated. If seed thresholds (0.92/0.85) don't separate them, pick a better embedding model or adjust thresholds — record the numbers in the README.

## §11 `auto` router

- Classify the **instruction**: the last sentence/question of the last user message (+ first 300 chars), so long pasted context doesn't look "hard".
- `signals.py`: regex weights. Smart: prove/disprove/proof, design, architect, compare, trade-off, estimate, explain why/how, debug, root cause, likely causes, migration plan, algorithm/complexity/O(…), consistency/partition, justify/recommend. Fast: translate, convert, define/what does … mean, capital of, extract, rewrite/rephrase, who is/what is the timestamp (lookup over given text), one-line, divisible.
- `knn.py`: cosine k=5 vote against `data/router_examples.jsonl` (~60 self-written prompts, balanced; **never** the eval prompts).
- Score = 0.6·knn_p_smart + 0.4·signal_score → `smart` if ≥ 0.5. Embedder down ⇒ signals only.
- `route_reason` e.g. `smart: score=0.82 knn=0.80 signals=[proof]`; header `x-prism-route: smart`.
- `cli eval-routing` → JSON `{total, correct, accuracy, baseline_length_accuracy, cases:[{id, expected, actual, reason}]}`.

## §12 API

Data plane (virtual key, `Authorization: Bearer`):
- `POST /v1/chat/completions` — headers on every response: `x-prism-provider`, `x-prism-cache`, `x-prism-fallback`, `x-prism-cost-usd` (non-stream), `x-prism-request-id`, `x-prism-route` (auto).
- `GET /v1/models` — aliases the key may use (OpenAI list shape).
- `GET /health` (liveness) · `GET /ready` (Postgres + Redis).

Admin (JWT, `Authorization: Bearer <jwt>`; single admin from env `ADMIN_USERNAME` / `ADMIN_PASSWORD_HASH`):
- `POST /admin/auth/login` → `{access_token, expires_in}` (30 min).
- `GET /admin/usage?key=&from=&to=` → brief's shape + `cache_hits`, `rejections`; `key` optional (all keys).
- `GET /admin/usage/daily?key=&from=&to=` → per-day rows for charts.
- `GET /admin/logs?key=&status=&limit=50&cursor=` → newest first, keyset on `id` (UUIDv7).
- `GET /admin/cache/stats` → per key: hits, misses, hit_rate, saved_usd (estimate from served_by prices).
- `GET /admin/keys` → seed config + month spend + budget remaining (no hashes).

Errors (OpenAI envelope `{"error":{"message","type","code"}}`):
`400 invalid_request_error` · `401 authentication_error` · `403 model_not_allowed` · `404 not_found_error` · `413 request_too_large` · `429 rate_limit_exceeded` (+`Retry-After`) · `402 budget_exceeded` · `502 upstream_error` · `503 service_unavailable` (Redis down → fail closed).

CORS: console origin only; `expose_headers` must list all `x-prism-*` (browser can't read them otherwise).

## §13 Console (Next.js)

Pages: **Login** · **Overview** (totals, per-key usage table, cache hit rate, spend-by-day chart) · **Keys** (limits, allowlist, budget gauge) · **Logs** (filters, cursor pagination, 5 s polling) · **Playground** (key + alias + prompt + stream toggle; live tokens + response headers).
Auth: Next route handler calls `/admin/auth/login`, stores JWT in an httpOnly cookie; admin calls go through route handlers. Playground calls the gateway directly from the browser with the demo key the user types.

## §14 Usage writer

In-process `asyncio.Queue`; background task flushes every 250 ms or 200 events: one transaction = insert `request_logs` rows + upsert `usage_daily`. Flushed on shutdown. Documented limitation: a hard crash loses ≤ 250 ms of log rows (budget counters in Redis are unaffected). Scale path: Redis Streams + separate worker.

## §15 Deployment

`docker-compose.yml`: `postgres` (`pgvector/pgvector:pg18`, volume at `/var/lib/postgresql` — PG18 moved its data dir), `redis` (`redis:8`), `mock-alpha`, `mock-beta` (python slim running `scripts/mock_provider.py`), `gateway` (migrate + seed on start, then uvicorn). Home server behind Cloudflare Tunnel; console on Vercel.

## §16 Verification

`smoke_test.py` all PASS (warns explained) · `load_test.py --key prism-sk-free-7g8h9i --rpm-limit 10` zero over-admission + totals equal `/admin/usage` · `cli eval-routing` ≥ 80% (target 85%) · failover drill (down / slow 3000 ms / flaky 0.3 / restore) · cache isolation (same prompt, two keys → miss) · `scripts/verify.sh` writes `reports/verification.md`.