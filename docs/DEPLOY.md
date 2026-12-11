# Deploying Prism on the home server

Backend only (sections 1-4); the console deploys to Vercel separately (section 5).

Live environments: **dev** = https://api-prism-dev.obtuse.in (running, H2 done); **prod** = https://api-prism.obtuse.in.

## 0. Per-environment layout on the home server

Each environment is its own compose project with its own env file, kept outside the repo:

- `/etc/prism/<env>.env` (e.g. `dev.env`, `prod.env`) holds every secret and setting; it is symlinked as `.env` in the checkout (`ln -s /etc/prism/dev.env .env`), so compose's `env_file` and variable interpolation both read it.
- `COMPOSE_PROJECT_NAME=prism-<env>` is set per environment (in that env file), so containers, networks and volumes (`pgdata`, `models`) never collide between environments.
- Host ports are configurable and bound to `127.0.0.1`: `PRISM_GATEWAY_PORT` (default 8080), `PRISM_PG_PORT` (5433), `PRISM_REDIS_PORT` (6379), `PRISM_ALPHA_PORT` (9001), `PRISM_BETA_PORT` (9002). Give each environment its own set so they can run side by side; the tunnel points at that environment's `PRISM_GATEWAY_PORT`.

| Env | `COMPOSE_PROJECT_NAME` | `PRISM_GATEWAY_PORT` | `PRISM_PG_PORT` | `PRISM_REDIS_PORT` | `PRISM_ALPHA_PORT` / `PRISM_BETA_PORT` |
|---|---|---|---|---|---|
| dev | `prism-dev` | 8081 | 5434 | 6390 | 9101 / 9102 |
| prod (planned; verify free with `ss -ltn`) | `prism-prod` | 8080 | 5435 | 6391 | 9201 / 9202 |

`CONSOLE_ORIGIN` in each env file must list the console origins for that environment (see section 5).

## 1. Stack

```bash
git clone <repo> && cd Prism
cp .env.example .env        # then edit (see below)
docker compose up -d --build
docker compose ps           # gateway should become "healthy" (first start downloads the embedding model into the `models` volume)
curl -s http://127.0.0.1:8080/health
```

`gateway` runs `alembic upgrade head && python -m app.cli seed` (both idempotent) and then uvicorn. Compose overrides `DATABASE_URL` / `REDIS_URL` to the in-network service names; everything else comes from `.env` (never baked into the image).

`.env` (on the server, a symlink to `/etc/prism/<env>.env`) values that matter in production:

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

A dedicated tunnel named `prism` (separate from any other tunnel on the box) runs as a docker container with host networking, so it can reach the loopback-bound gateway ports. Its token lives in `/etc/prism/tunnel.env` (`TUNNEL_TOKEN=...`), owned `root:<user>` with mode 640 (the docker CLI reads it as that user, so 600 would fail):

```bash
docker run -d --name prism-tunnel --restart unless-stopped --network host   --env-file /etc/prism/tunnel.env   cloudflare/cloudflared:latest tunnel --no-autoupdate run
```

Public hostnames are managed in the Cloudflare Zero Trust dashboard (Networks > Tunnels > `prism` > Public Hostname), one per environment:

| Hostname | Service type | URL |
|---|---|---|
| `api-prism-dev.obtuse.in` | **HTTP** | `127.0.0.1:<dev PRISM_GATEWAY_PORT>` |
| `api-prism.obtuse.in` | **HTTP** | `127.0.0.1:<prod PRISM_GATEWAY_PORT>` |

**Gotcha:** the service type must be **HTTP** to `127.0.0.1:<port>`: not HTTPS (the gateway speaks plain HTTP; TLS terminates at Cloudflare) and not `localhost` (it can resolve to `::1`, where nothing listens, so the tunnel returns 502).

`/admin/*` is reachable through the tunnel and protected only by the admin JWT. Putting Cloudflare Access in front of it is future work.

## 3. Verify streaming over the tunnel (H2)

Create a key in the console (Overview > Create key) and export it as `PRISM_KEY`; never commit it. `-N` disables curl's buffering. Chunks must arrive one by one, not all at the end:

```bash
curl -N https://api-prism.obtuse.in/v1/chat/completions \
  -H "Authorization: Bearer $PRISM_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"live","stream":true,"messages":[{"role":"user","content":"Count from 1 to 10, one number per line."}]}'
```

Expect `data: {...}` lines appearing progressively and a final `data: [DONE]`. Also check the headers (`curl -i`): `x-prism-provider`, `x-prism-request-id`. If everything arrives in one burst, something upstream is buffering (a proxy in front of the tunnel); the gateway itself sends `X-Accel-Buffering: no` and `Cache-Control: no-cache`.

**Production keys.** The seeded demo keys (including `prism-sk-playground-9x8y7z`) come from the public starter data and are in git history, so treat them as public. In prod, disable the seeded playground key (console Overview > Disable on the `playground` row, or `PATCH /admin/keys/{id}` with `{"status":"disabled"}`) and use a private key created in the console for the Playground and for testing. The `live` alias reaches paid providers.

## 4. Operations

- Logs: `docker compose logs -f gateway`
- Update: `git pull && docker compose up -d --build gateway`
- Reset the demo budget key: `docker compose exec gateway python -m app.cli reset-demo` (added in S19)
- Public streaming evidence: `reports/streaming_public.txt`.

## 5. Console on Vercel (F6 / H3)

The console is a Next.js app in `console/`. Two env vars, both safe to be public-facing config:

| Variable | Scope | Purpose |
|---|---|---|
| `PRISM_API_URL` | server only | admin proxy and login (`/api/admin/*`, `/api/auth/*`) call the backend with the admin JWT held in an httpOnly cookie |
| `NEXT_PUBLIC_GATEWAY_URL` | browser (inlined at build) | the Playground calls the gateway directly with a virtual key |

`NEXT_PUBLIC_GATEWAY_URL` is the only `NEXT_PUBLIC_*` variable and holds a public URL, no secret. Never add the admin password, JWT secret or any provider key to Vercel.

Values:

| Vercel environment | Branch | `PRISM_API_URL` and `NEXT_PUBLIC_GATEWAY_URL` |
|---|---|---|
| Production | `main` | `https://api-prism.obtuse.in` |
| Preview | `dev` | `https://api-prism-dev.obtuse.in` |

Steps:

1. Vercel dashboard > Add New > Project > import the GitHub repo.
2. Configure: **Root Directory = `console`**, **Framework Preset = Next.js** (build/install commands default), Production Branch = `main` (Settings > Git).
3. Settings > Environment Variables: add both variables for **Production** = prod URL; add both for **Preview**, with *Git Branch* = `dev`, = dev URL. (Both must be set for each environment; `NEXT_PUBLIC_*` is baked in at build, so change = redeploy.)
4. Deploy. Note the production URL (e.g. `https://<project>.vercel.app`) and the stable branch URL of the dev preview (`https://<project>-git-dev-<user>.vercel.app`).
5. Add the origins to the backend env files, then recreate the gateway (`docker compose up -d gateway`; restart does not reload env):
   - `/etc/prism/prod.env`: `CONSOLE_ORIGIN=https://<project>.vercel.app`
   - `/etc/prism/dev.env`: `CONSOLE_ORIGIN=https://<project>-git-dev-<user>.vercel.app,http://localhost:3100`
6. Verify: open the site, log in (admin), Overview loads; Playground > paste a virtual key > Load models > Send streams tokens.

CORS only takes exact origins, so wildcard preview URLs (`<project>-<hash>-<user>.vercel.app`, one per commit) are **not** supported. Preview deployments only work from the stable branch URL above. Only the Playground needs CORS (the admin calls are server-side, same-origin to the console).
