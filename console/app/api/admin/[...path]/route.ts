import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { COOKIE, adminFetch } from "@/lib/api";

// Allowlisted proxy: the browser never sees the JWT, and only these admin calls are reachable.
const READ = new Set(["usage", "usage/daily", "keys", "logs", "cache/stats", "aliases", "providers/health"]);
const KEY_ID = /^keys\/[0-9a-f-]{36}$/i;

type Ctx = { params: Promise<{ path: string[] }> };

async function forward(request: Request, ctx: Ctx, method: "GET" | "POST" | "PATCH") {
  const { path } = await ctx.params;
  const joined = path.join("/");
  const allowed =
    method === "GET" ? READ.has(joined) : method === "POST" ? joined === "keys" : KEY_ID.test(joined);
  if (!allowed) return NextResponse.json({ error: "Not found" }, { status: 404 });
  if (method !== "GET") {
    // Cookie is SameSite=Lax; also require a same-origin Origin header on mutations.
    const origin = request.headers.get("origin");
    let sameOrigin = false;
    try {
      sameOrigin = !!origin && new URL(origin).host === new URL(request.url).host;
    } catch {
      // malformed or "null" origin
    }
    if (!sameOrigin) {
      return NextResponse.json({ error: "Forbidden" }, { status: 403 });
    }
  }
  const token = (await cookies()).get(COOKIE)?.value;
  if (!token) return NextResponse.json({ error: "Unauthenticated" }, { status: 401 });
  const search = method === "GET" ? new URL(request.url).search : "";
  let upstream: Response;
  try {
    upstream = await adminFetch(
      `${joined}${search}`,
      token,
      method === "GET"
        ? undefined
        : { method, body: await request.text(), headers: { "Content-Type": "application/json" } },
    );
  } catch {
    return NextResponse.json({ error: "Backend unreachable" }, { status: 502 });
  }
  const body = await upstream.text();
  const res = new NextResponse(body, {
    status: upstream.status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
  if (upstream.status === 401) res.cookies.set(COOKIE, "", { path: "/", maxAge: 0 }); // expired JWT
  return res;
}

export const GET = (r: Request, c: Ctx) => forward(r, c, "GET");
export const POST = (r: Request, c: Ctx) => forward(r, c, "POST");
export const PATCH = (r: Request, c: Ctx) => forward(r, c, "PATCH");
