// What the service worker keeps (docs/18 U6). Shared by `src/sw.ts` and the page, without any
// DOM or worker API so that Vitest checks it as is.

/** Runtime cache of the API answers (NetworkFirst), emptied at login and logout. */
export const CACHE_API = "serreia-api";
/** Header added by the service worker to an answer read from `CACHE_API`: its `Date`. */
export const EN_TETE_CACHE = "X-SerreIA-Cache";
/** Network wait before falling back on the cache, in seconds. */
export const DELAI_RESEAU_S = 4;
/** Bounds of `CACHE_API`: entries (the oldest go first) and age. */
export const API_MAX_ENTREES = 200;
export const API_MAX_AGE_S = 7 * 24 * 3600;

/** Paths that are not pages of the application: the fallback to `index.html` leaves them to
 * the server (API, WebSocket, OpenAPI documentation, supervision). */
export const NAVIGATION_EXCLUE: RegExp[] = [
  /^\/api(\/|$)/,
  /^\/ws(\/|$)/,
  /^\/docs(\/|$)/,
  /^\/redoc(\/|$)/,
  /^\/openapi\.json$/,
  /^\/healthz$/,
  /^\/metrics$/,
];

/** API reads never kept: the session (`/api/auth`), the captures (binary, token in `?jeton=`),
 * and states that would be wrong once stale (health of the services, clock of the replay). */
const API_EXCLUE: RegExp[] = [
  /^\/api\/auth(\/|$)/,
  /^\/api\/images(\/|$)/,
  /^\/api\/health$/,
  /^\/api\/horloge$/,
];

/** Whether a request goes through the API cache: same-origin GET of `/api/…`, outside the
 * exclusions, with no token in the URL. */
export function apiEnCache(url: URL, methode: string, origine: string): boolean {
  if (methode.toUpperCase() !== "GET" || url.origin !== origine) return false;
  if (!url.pathname.startsWith("/api/")) return false;
  if (url.searchParams.has("jeton")) return false;
  return !API_EXCLUE.some((r) => r.test(url.pathname));
}

/** Whether an answer of the network may be stored: a 200 in JSON, not marked `no-store`.
 * Errors (401 included) and streams (SSE) are never kept. */
export function reponseACacher(reponse: Response): boolean {
  if (reponse.status !== 200 || reponse.type === "opaque") return false;
  if (!(reponse.headers.get("Content-Type") ?? "").includes("application/json")) return false;
  return !/no-store/i.test(reponse.headers.get("Cache-Control") ?? "");
}

/** The cached answer marked with `EN_TETE_CACHE` (its `Date`, else "1"), so that the page
 * knows it shows stored data. */
export function marquerCache(reponse: Response): Response {
  const headers = new Headers(reponse.headers);
  headers.set(EN_TETE_CACHE, reponse.headers.get("Date") ?? "1");
  return new Response(reponse.body, {
    status: reponse.status,
    statusText: reponse.statusText,
    headers,
  });
}
