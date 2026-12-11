export const COOKIE = "prism_token";

export function apiBase(): string {
  return (process.env.PRISM_API_URL ?? "http://127.0.0.1:8080").replace(/\/$/, "");
}

/** Server-side fetch of a backend admin path, forwarding the JWT from the httpOnly cookie. */
export async function adminFetch(path: string, token: string, init?: RequestInit): Promise<Response> {
  return fetch(`${apiBase()}/admin/${path.replace(/^\//, "")}`, {
    ...init,
    headers: { ...init?.headers, Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
}
