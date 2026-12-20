// HTTP client of the API (docs/12 §3): JSON, session token, readable errors.
import { signalerReponse, viderCacheApi } from "@/pwa/etat";

const TOKEN_KEY = "serreia.jeton";

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null) {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* private mode: the session lasts as long as the page */
  }
  // The answers stored by the service worker belong to the previous session (docs/18 U6).
  void viderCacheApi();
  window.dispatchEvent(new Event("serreia:auth"));
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(detail);
  }
}

function detailOf(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d))
      return d
        .map((e: { loc?: unknown[]; msg?: string }) =>
          [e.loc?.slice(1).join("."), e.msg].filter(Boolean).join(" : "),
        )
        .join(" ; ");
  }
  return `erreur HTTP ${status}`;
}

export function authHeaders(): Record<string, string> {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

/** `ok`: error statuses whose body is the answer all the same (503 of `GET /api/health`). */
export async function api<T = unknown>(
  path: string,
  init: { method?: string; body?: unknown; params?: Record<string, unknown>; ok?: number[] } = {},
): Promise<T> {
  const url = new URL(`/api${path}`, window.location.origin);
  for (const [k, v] of Object.entries(init.params ?? {})) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => url.searchParams.append(k, String(x)));
    else url.searchParams.set(k, String(v));
  }
  const method = init.method ?? (init.body !== undefined ? "POST" : "GET");
  const res = await fetch(url, {
    method,
    headers: {
      ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...authHeaders(),
    },
    body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
  });
  if (method === "GET") signalerReponse(res);
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok && !init.ok?.includes(res.status)) {
    if (res.status === 401) window.dispatchEvent(new Event("serreia:login"));
    throw new ApiError(res.status, detailOf(body, res.status));
  }
  return body as T;
}

/** URL of a capture for an `<img>`: it sends no header, so the session token goes in
 * `?jeton=` (docs/18 A2). */
export function imageUrl(imageId: string, gradcam = false): string {
  const params = new URLSearchParams();
  if (gradcam) params.set("gradcam", "1");
  const token = getToken();
  if (token) params.set("jeton", token);
  const query = params.toString();
  return `/api/images/${encodeURIComponent(imageId)}${query ? `?${query}` : ""}`;
}
