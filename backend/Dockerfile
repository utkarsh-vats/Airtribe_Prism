FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    FASTEMBED_CACHE_PATH=/models HF_HOME=/models/hf

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY app ./app
COPY data ./data
COPY migrations ./migrations

RUN useradd --system --create-home --uid 10001 prism && mkdir /models && chown prism /models
USER prism
EXPOSE 8080

HEALTHCHECK --interval=5s --timeout=3s --start-period=60s --retries=20 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/health')"

# migrate + seed (both idempotent), then serve
CMD ["sh", "-c", "alembic upgrade head && python -m app.cli seed && exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers"]
