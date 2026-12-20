// State of the PWA seen by the page (docs/18 U6): data read from the cache of the service
// worker, new version waiting. A small external store, read with `usePwa()`.
import { useSyncExternalStore } from "react";
import { CACHE_API, EN_TETE_CACHE } from "./regles";

export type EtatPwa = {
  /** `Date` of the last API answer read from the cache, null when it came from the network. */
  cache: string | null;
  /** Activates the waiting version and reloads the page; null when there is none. */
  mettreAJour: (() => void) | null;
};

let etat: EtatPwa = { cache: null, mettreAJour: null };
const abonnes = new Set<() => void>();

function changer(partiel: Partial<EtatPwa>) {
  etat = { ...etat, ...partiel };
  abonnes.forEach((f) => f());
}

function abonner(f: () => void) {
  abonnes.add(f);
  return () => abonnes.delete(f);
}

export function usePwa(): EtatPwa {
  return useSyncExternalStore(abonner, () => etat);
}

/** Called on every API read: the service worker marks the answers it takes from its cache. */
export function signalerReponse(reponse: Response) {
  const cache = reponse.headers?.get(EN_TETE_CACHE) ?? null; // headers absent from some mocks
  if (cache !== etat.cache) changer({ cache });
}

/** Text of the cache indicator: "Données en cache (réponse de 14:05)". */
export function libelleCache(cache: string): string {
  const date = new Date(/GMT$/.test(cache) ? cache : NaN); // HTTP date, or "1" without one
  if (Number.isNaN(date.getTime())) return "Données en cache (hors ligne).";
  const quand = date.toLocaleString("fr-FR", {
    ...(Date.now() - date.getTime() > 20 * 3600_000 ? { day: "numeric", month: "short" } : {}),
    hour: "2-digit",
    minute: "2-digit",
  });
  return `Données en cache (réponse de ${quand}).`;
}

export function proposerMiseAJour(appliquer: () => void) {
  changer({ mettreAJour: appliquer });
}

export function ignorerMiseAJour() {
  changer({ mettreAJour: null });
}

/** Empties the stored API answers (login, logout): another session never reads them. */
export async function viderCacheApi() {
  if (typeof caches === "undefined") return;
  try {
    await caches.delete(CACHE_API);
  } catch {
    /* storage refused (private mode): nothing stored either */
  }
}

/** Back to the initial state (tests). */
export function reinitialiserPwa() {
  changer({ cache: null, mettreAJour: null });
}
