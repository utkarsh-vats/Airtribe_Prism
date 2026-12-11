# CLAUDE.md — Prism

LLM gateway capstone. Spec: `docs/DESIGN.md` (numbered sections). Runbook: `local_docs/project-plan.md`. State: `local_docs/PROGRESS.md`. Deadline 12 Dec 2026, 23:59 IST.

## Mode: autonomous between gates
- Follow `local_docs/project-plan.md` §A exactly: work through steps **without asking**, and pause only at ⛔ GATES, 🙋 HUMAN actions, or the "Stop early" conditions.
- On start or "resume": read this file, `local_docs/PROGRESS.md`, and only the runbook section for the next unfinished step.
- Read only the DESIGN sections a step lists. Don't scan the repo or the starter pack unless a step says so.
- Keep `local_docs/PROGRESS.md` current after every step; it's how the next session resumes.

## Git
- **Never** `git commit`, `git push`, `git reset`, `git rebase`, or amend. The user commits at gates.
- At a gate, suggest one conventional-commit line. No AI attribution, no Co-Authored-By.

## Files you must not change unless a step says so
`docs/DESIGN.md`, `local_docs/project-plan.md`, `CLAUDE.md`, starter scripts in `backend/scripts/` (mock_provider.py, smoke_test.py, load_test.py), `.env`.
`local_docs/PRESENTATION.md` changes only at gates, and only with evidence.

## Code rules
- Async on the request path; type hints; Pydantic v2; SQLAlchemy 2 Core; thin routes, logic in services.
- Money: `Decimal` only, round once (DESIGN §7). Never floats for money.
- Providers only through `app/providers/` adapters; core code never hard-codes a provider URL or SDK.
- Never use: aioredis, python-jose, passlib, psycopg2, requests (in async code). Add deps with `uv add`.
- `.env` files are off-limits. Never open, read, cat, grep, source, parse or print any `.env*` file other than `.env.example` — not with any tool or command, not even to check a single value or whether key exists. If a step depends on a value in `.env`, stop and ask me to check it, telling me exactly which variable and what it should look like. New env vars go in `.env.example` with placeholder values only.
- Raise `PrismError` subclasses; never forward upstream error bodies or keys.

## Tests
- pytest with real Postgres + Redis (docker compose); providers via `fake.py` or respx; no network.
- No sleeps-as-sync, no wall-clock dependence, seeded randomness.
- Report only failures: `uv run pytest -q`, `uv run ruff check`.

## Commands
- `docker compose up -d postgres redis mock-alpha mock-beta`
- `cd backend && uv run alembic upgrade head && uv run python -m app.cli seed`
- `uv run uvicorn app.main:app --port 8080` (background for checks; stop it after)

## Token economy (the user is on a limited plan)
- Don't paste large files or full test output into the conversation; summarise.
- Prefer editing over rewriting whole files.
- At each gate, if the session is long, recommend `/clear` then "resume".