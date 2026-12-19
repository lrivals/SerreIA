// Robust real time (docs/18 U3): tolerant decoding of the relayed messages, and the delay
// before reconnecting the WebSocket.

/** Close code of `WS /ws/live` without a valid session token (backend/api/live.py). */
export const UNAUTHORIZED = 4401;

export const BACKOFF = { baseMs: 1000, maxMs: 30_000 };

/** Delay before the attempt `attempt` (1, 2, …): exponential, capped, with "full jitter"
 * (uniform between half and all of it) so that the tabs do not come back all together. */
export function backoffDelay(
  attempt: number,
  random: () => number = Math.random,
  cfg = BACKOFF,
): number {
  const ceiling = Math.min(cfg.maxMs, cfg.baseMs * 2 ** Math.max(0, attempt - 1));
  return Math.round(ceiling / 2 + (random() * ceiling) / 2);
}

/** A JSON object of the WebSocket, or null (logged) when it is not one. */
export function parseJsonObject<T>(data: unknown): T | null {
  if (typeof data !== "string") return null;
  try {
    const value: unknown = JSON.parse(data);
    if (value && typeof value === "object" && !Array.isArray(value)) return value as T;
  } catch {
    /* logged below */
  }
  console.warn("temps réel : message illisible ignoré", data.slice(0, 200));
  return null;
}

/** URL of `WS /ws/live`, with the session token when there is one. */
export function liveUrl(
  location: Pick<Location, "protocol" | "host">,
  token: string | null,
): string {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const query = token ? `?jeton=${encodeURIComponent(token)}` : "";
  return `${proto}://${location.host}/ws/live${query}`;
}
