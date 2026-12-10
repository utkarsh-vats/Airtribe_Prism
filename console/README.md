# Prism console

Next.js admin console for the Prism gateway (Overview, Logs, Playground).

```bash
cp .env.example .env.local     # PRISM_API_URL (server-side), NEXT_PUBLIC_GATEWAY_URL (browser, Playground)
npm install
npm run dev                    # or: npm run build && npm start
```

- Login posts to `/api/auth/login`, which calls the backend `/admin/auth/login` and stores the JWT in an httpOnly cookie. The browser never sees the token.
- The UI reads admin data through `/api/admin/*`, a read-only proxy limited to `usage`, `usage/daily`, `keys`, `logs`, `cache/stats`.
- The backend `CONSOLE_ORIGIN` must include this app's origin (comma-separated list allowed; `npm run dev` serves on http://localhost:3100) (needed by the Playground, which calls the gateway directly).
