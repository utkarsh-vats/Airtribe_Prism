import { NextResponse } from "next/server";
import { COOKIE, apiBase } from "@/lib/api";

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  if (!body?.username || !body?.password) {
    return NextResponse.json({ error: "Username and password are required" }, { status: 400 });
  }
  let upstream: Response;
  try {
    upstream = await fetch(`${apiBase()}/admin/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: body.username, password: body.password }),
      cache: "no-store",
    });
  } catch {
    return NextResponse.json({ error: "Backend unreachable" }, { status: 502 });
  }
  if (upstream.status === 503) {
    return NextResponse.json({ error: "Admin login is disabled on the backend" }, { status: 503 });
  }
  if (upstream.status >= 500) {
    return NextResponse.json({ error: "Backend error" }, { status: 502 });
  }
  if (!upstream.ok) {
    return NextResponse.json({ error: "Invalid credentials" }, { status: 401 });
  }
  const { access_token, expires_in } = await upstream.json().catch(() => ({}));
  if (typeof access_token !== "string" || typeof expires_in !== "number") {
    return NextResponse.json({ error: "Unexpected backend response" }, { status: 502 });
  }
  const res = NextResponse.json({ ok: true });
  res.cookies.set(COOKIE, access_token, {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: expires_in,
  });
  return res;
}
