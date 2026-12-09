# Prism

An LLM gateway: one OpenAI-compatible endpoint in front of several providers, with virtual keys, rate limits, budgets, failover, streaming, a semantic cache and a difficulty router.

> Skeleton: sections are filled in P1 (notes to include are in `local_docs/PROGRESS.md`).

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

## Overview
## Architecture
## Configuration and environment variables
## API reference
## Design decisions
- Request-path order
- Routing and failover
- Cache scoping, identifier guard and thresholds
- Budgets and money (billed = provider cost + margin)
## Operations (`cli seed`, `set-allowlist`, `reset-demo`, `hash-password`)
## Limitations
## Future work
## Notes on Kulya
