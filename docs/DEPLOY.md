# Deploying Prism on the home server

Backend only; the console deploys to Vercel separately.

## 1. Stack

```bash
git clone <repo> && cd Prism
cp .env.example .env        # then edit (see below)
docker compose up -d --build
docker compose ps           # gateway should become "healthy" (first start downloads the embedding model into the `models` volume)
curl -s http://127.0.0.1:8080/health
```

`gateway` runs `alembic upgrade head && python -m app.cli seed` (both idempotent) and then uvicorn. Compose overrides `DATABASE_URL` / `REDIS_URL` to the in-network service names; everything else comes from `.env` (never baked into the image).

`.env` values that matter in production:

| Variable | Notes |
|---|---|
| `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH` | hash from `docker compose exec gateway python -m app.cli hash-password`. Wrap it in **single quotes** in `.env` (argon2 hashes contain `$`, which compose would interpolate). |
| `JWT_SECRET` | must be a real random value (e.g. `openssl rand -hex 32`); admin login is disabled (503) if empty or `change-me`. |
| `CONSOLE_ORIGIN` | comma-separated list of exact console origins (e.g. the Vercel URL plus `http://localhost:3100`); the only CORS origins allowed. `*` is never accepted. |
| `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | optional; the `live` alias falls through to `alpha/alpha-small` without them. |

After editing `.env`, run `docker compose up -d gateway` to recreate the container: `docker compose restart` does **not** reload `.env`. The gateway service uses `env_file`, so `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH` and `JWT_SECRET` reach the container without being listed under `environment:`.

Prices in `backend/data/model_pricing.json` are static config. Promotional prices (e.g. `gemini-3.7-flash`) must be updated when the promo ends, or tenants are under-billed.

Ports are bound to `127.0.0.1` only; the tunnel is the public entry point.

## 2. Cloudflare Tunnel

Ingress rule in `cloudflared`'s `config.yml`:

```yaml
ingress:
  - hostname: api-prism.obtuse.in
    service: http://localhost:8080      # or http://gateway:8080 if cloudflared runs in the compose network
  - service: http_status:404
```

```bash
cloudflared tunnel route dns <tunnel-name> api-prism.obtuse.in
cloudflared tunnel run <tunnel-name>
```

## 3. Verify streaming over the tunnel (H2)

`-N` disables curl's buffering. Chunks must arrive one by one, not all at the end:

```bash
curl -N https://api-prism.obtuse.in/v1/chat/completions \
  -H "Authorization: Bearer prism-sk-playground-9x8y7z" \
  -H "Content-Type: application/json" \
  -d '{"model":"live","stream":true,"messages":[{"role":"user","content":"Count from 1 to 10, one number per line."}]}'
```

Expect `data: {...}` lines appearing progressively and a final `data: [DONE]`. Also check the headers (`curl -i`): `x-prism-provider`, `x-prism-request-id`. If everything arrives in one burst, something upstream is buffering (a proxy in front of the tunnel); the gateway itself sends `X-Accel-Buffering: no` and `Cache-Control: no-cache`.

## 4. Operations

- Logs: `docker compose logs -f gateway`
- Update: `git pull && docker compose up -d --build gateway`
- Reset the demo budget key: `docker compose exec gateway python -m app.cli reset-demo` (added in S19)
