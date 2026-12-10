import { NextResponse, type NextRequest } from "next/server";

const COOKIE = "prism_token";

// Cheap gate only: presence of the cookie. The backend verifies the JWT on every admin call.
export function proxy(request: NextRequest) {
  const authed = Boolean(request.cookies.get(COOKIE)?.value);
  const { pathname } = request.nextUrl;
  if (pathname === "/login") {
    return authed ? NextResponse.redirect(new URL("/", request.url)) : NextResponse.next();
  }
  if (!authed) return NextResponse.redirect(new URL("/login", request.url));
  return NextResponse.next();
}

export const config = { matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"] };
