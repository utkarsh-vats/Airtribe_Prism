import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { COOKIE, adminFetch } from "@/lib/api";

// Read-only proxy: the browser never sees the JWT, and only these admin reads are reachable.
const ALLOWED = new Set(["usage", "usage/daily", "keys", "logs", "cache/stats"]);

export async function GET(request: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  const joined = path.join("/");
  if (!ALLOWED.has(joined)) return NextResponse.json({ error: "Not found" }, { status: 404 });
  const token = (await cookies()).get(COOKIE)?.value;
  if (!token) return NextResponse.json({ error: "Unauthenticated" }, { status: 401 });
  const search = new URL(request.url).search;
  let upstream: Response;
  try {
    upstream = await adminFetch(`${joined}${search}`, token);
  } catch {
    return NextResponse.json({ error: "Backend unreachable" }, { status: 502 });
  }
  const body = await upstream.text();
  const res = new NextResponse(body, {
    status: upstream.status,
    headers: { "Content-Type": "application/json" },
  });
  if (upstream.status === 401) res.cookies.set(COOKIE, "", { path: "/", maxAge: 0 }); // expired JWT
  return res;
}
