# CLAUDE.md — Prism

LLM gateway capstone. Spec: `DESIGN.md` (numbered sections). Plan: `project-plan.md`. Deadline 12 Dec 2026.

## How to work
- Do **one step** per prompt, then stop. Never start the next step.
- Read only the files and DESIGN.md sections the prompt names. Don't scan the whole repo.
- Never `git commit`, `git push` or rewrite history. End every step with: a short summary for review, the commands you ran, and a one-line conventional-commit message suggestion (no AI attribution, no Co-Authored-By).
- Don't edit `DESIGN.md`, `project-plan.md` or `PRESENTATION.md` unless the prompt says so. If the spec is wrong or unclear, stop and say so.
- Don't modify files in `backend/scripts/` copied from the starter repo (mock_provider, smoke_test, load_test).

## Code rules
- Python: async everywhere on the request path; type hints; Pydantic v2; SQLAlchemy 2 Core (no ORM sessions); repositories/services, thin routes.
- Money: `Decimal` only, round once (DESIGN §7). No floats for money, ever.
- Providers only via `providers/` adapters; core code never imports a provider SDK or URL.
- Never use: aioredis, python-jose, passlib, psycopg2, requests (in async code). Add deps with `uv add`.
- No secrets in code or logs; new env vars go in `.env.example`.
- Errors: raise `PrismError` subclasses; never leak upstream bodies or provider keys.

## Tests
- pytest, real Postgres + Redis from docker compose; provider calls via `providers/fake.py` or respx. No network in tests.
- No sleeps-as-sync, no wall-clock dates, no flaky randomness (seed it).
- Run `uv run pytest -q` (quiet) and `uv run ruff check`; report only failures.

## Commands
- `docker compose up -d postgres redis mock-alpha mock-beta`
- `cd backend && uv run alembic upgrade head && uv run python -m app.cli seed`
- `uv run uvicorn app.main:app --reload --port 8080`