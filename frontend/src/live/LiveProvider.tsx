// `WS /ws/live` (docs/12 §3): the bus relayed by the server. Each message invalidates the
// queries it makes stale (throttled), so every screen follows the greenhouse live.
// Robust (docs/18 U3): unreadable messages are dropped, the reconnection backs off
// (exponential, capped, jittered), the session token goes in `?jeton=` and a refusal
// (close 4401) asks for a login instead of retrying.
// `sim_arrete` (docs/18 A7): the simulation thread of `--mqtt sim` died; sent again on each
// connection while it is the case, so a reconnection to a restarted API clears it.
import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { getToken } from "@/api/client";
import { UNAUTHORIZED, backoffDelay, liveUrl, parseJsonObject } from "./reconnect";

export interface LiveEvent {
  kind:
    | "capteur"
    | "vision"
    | "alerte"
    | "cmd"
    | "etat"
    | "status"
    | "decision"
    | "info"
    | "sim_arrete";
  zone: string | null;
  subject: string | null;
  payload: unknown;
}

const STALE: Record<string, string[][]> = {
  capteur: [["tableau"], ["mesures"]],
  vision: [["tableau"], ["vision"], ["plan"]],
  alerte: [["tableau"], ["alertes"]],
  etat: [["tableau"], ["actionneurs"]],
  cmd: [["decisions"], ["arbre"]],
  decision: [["tableau"], ["decisions"], ["arbre"], ["plan"], ["conversations"]],
  status: [["noeuds"]],
  sim_arrete: [["health"]],
};
const THROTTLE_MS = 3000;
/** Window event: reconnect now, without waiting for the backoff ("Réessayer" button). */
export const RECONNECT_EVENT = "serreia:live-reconnect";

interface Live {
  connected: boolean;
  last: LiveEvent | null;
  received: number;
  /** Next attempt after a loss of the connection (null: connected, or never lost). */
  reconnect: { attempt: number; at: number } | null;
  /** The server refused the session token: waiting for a login. */
  unauthorized: boolean;
  /** The integrated simulation died (`sim_arrete`), with its error. */
  simArrete: { erreur: string | null } | null;
  /** Every event, not only the last one (game view, docs/13 §5); returns the unsubscribe. */
  subscribe: (fn: (e: LiveEvent) => void) => () => void;
}

const listeners = new Set<(e: LiveEvent) => void>();
const subscribe = (fn: (e: LiveEvent) => void) => {
  listeners.add(fn);
  return () => void listeners.delete(fn);
};

const INITIAL: Live = {
  connected: false,
  last: null,
  received: 0,
  reconnect: null,
  unauthorized: false,
  simArrete: null,
  subscribe,
};

const simError = (payload: unknown): string | null => {
  const erreur = (payload as { erreur?: unknown } | null)?.erreur;
  return typeof erreur === "string" ? erreur : null;
};
const LiveContext = createContext<Live>(INITIAL);
export const useLive = () => useContext(LiveContext);

export function LiveProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [state, setState] = useState<Live>(INITIAL);
  const pending = useRef(new Set<string>());
  const timer = useRef<number | null>(null);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let retry: number | null = null;
    let attempt = 0;
    let closed = false;

    const flush = () => {
      timer.current = null;
      for (const key of pending.current) qc.invalidateQueries({ queryKey: JSON.parse(key) });
      pending.current.clear();
    };

    const connect = () => {
      retry = null;
      const socket = new WebSocket(liveUrl(window.location, getToken()));
      ws = socket;
      socket.onopen = () => {
        attempt = 0;
        setState((s) => ({
          ...s,
          connected: true,
          reconnect: null,
          unauthorized: false,
          simArrete: null,
        }));
      };
      socket.onclose = (ev) => {
        if (ws !== socket) return; // replaced by restart()
        ws = null;
        if (closed) return;
        if (ev.code === UNAUTHORIZED) {
          setState((s) => ({ ...s, connected: false, reconnect: null, unauthorized: true }));
          window.dispatchEvent(new Event("serreia:login"));
          return; // until the login (serreia:auth)
        }
        attempt += 1;
        const delay = backoffDelay(attempt);
        retry = window.setTimeout(connect, delay);
        setState((s) => ({
          ...s,
          connected: false,
          reconnect: { attempt, at: Date.now() + delay },
        }));
      };
      socket.onmessage = (msg) => {
        const e = parseJsonObject<LiveEvent>(msg.data);
        if (e === null || typeof e.kind !== "string") return;
        const simArrete = e.kind === "sim_arrete" ? { erreur: simError(e.payload) } : undefined;
        setState((s) => ({
          ...s,
          last: e,
          received: s.received + 1,
          simArrete: simArrete ?? s.simArrete,
        }));
        listeners.forEach((fn) => fn(e));
        for (const key of STALE[e.kind] ?? []) pending.current.add(JSON.stringify(key));
        if (timer.current === null) timer.current = window.setTimeout(flush, THROTTLE_MS);
      };
    };

    /** Reconnects now (new token, network back), whatever the state. */
    const restart = () => {
      if (closed) return;
      if (retry !== null) window.clearTimeout(retry);
      const old = ws;
      ws = null;
      old?.close();
      attempt = 0;
      setState((s) => ({ ...s, connected: false, reconnect: null }));
      connect();
    };
    const onOnline = () => {
      if (ws === null || ws.readyState !== WebSocket.OPEN) restart();
    };

    connect();
    window.addEventListener("serreia:auth", restart);
    window.addEventListener(RECONNECT_EVENT, onOnline);
    window.addEventListener("online", onOnline);
    return () => {
      closed = true;
      window.removeEventListener("serreia:auth", restart);
      window.removeEventListener(RECONNECT_EVENT, onOnline);
      window.removeEventListener("online", onOnline);
      if (retry !== null) window.clearTimeout(retry);
      if (timer.current !== null) window.clearTimeout(timer.current);
      ws?.close();
    };
  }, [qc]);

  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}
