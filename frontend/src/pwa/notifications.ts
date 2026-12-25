// Web Push notifications of the critical alerts (docs/18 U6): what the service worker shows
// and opens, and the state of the setting. No DOM or worker API, so that Vitest checks it as
// is (like `regles.ts`); the browser calls are in `abonnement.ts`.

/** Page opened by a notification without a usable `url`: the dashboard and its alerts. */
export const PAGE_DEFAUT = "/tableau";
/** Icon of the notifications (manifest icon, PNG: SVG is not shown everywhere). */
export const ICONE = "/icons/pwa-192.png";

export interface NotificationLue {
  titre: string;
  options: {
    body: string;
    tag: string;
    icon: string;
    badge: string;
    lang: string;
    data: { url: string };
  };
}

function texte(v: unknown): string | undefined {
  return typeof v === "string" && v.trim() ? v : undefined;
}

/** The notification of a push payload (JSON of `backend/push.py`: `titre`, `corps`, `url`,
 * `tag`). An unreadable payload still shows something: the browser asks for a notification
 * at every push (`userVisibleOnly`). */
export function lireNotification(charge: string | null | undefined): NotificationLue {
  let data: Record<string, unknown> = {};
  try {
    const v: unknown = charge ? JSON.parse(charge) : {};
    if (v && typeof v === "object" && !Array.isArray(v)) data = v as Record<string, unknown>;
  } catch {
    /* not JSON: the default text */
  }
  return {
    titre: texte(data.titre) ?? "SerreIA : alerte critique",
    options: {
      body: texte(data.corps) ?? "Ouvrir le tableau de bord pour voir l'alerte.",
      tag: texte(data.tag) ?? "serreia-alerte",
      icon: ICONE,
      badge: ICONE,
      lang: "fr",
      data: { url: texte(data.url) ?? PAGE_DEFAUT },
    },
  };
}

/** Absolute URL opened by a click: the `url` of the notification when it is a page of this
 * origin, else the default page. Never another site. */
export function urlCible(data: unknown, origine: string): string {
  const brute =
    data && typeof data === "object" && "url" in data ? (data as { url: unknown }).url : null;
  if (typeof brute === "string") {
    try {
      const u = new URL(brute, origine);
      if (u.origin === origine) return u.href;
    } catch {
      /* unreadable: the default page */
    }
  }
  return new URL(PAGE_DEFAUT, origine).href;
}

/** Index of the window to focus among the open ones (their URLs): the one already on the
 * target, else the first of this origin; undefined: open a new window. */
export function fenetreACibler(urls: readonly string[], cible: string): number | undefined {
  const origine = new URL(cible).origin;
  const exacte = urls.indexOf(cible);
  if (exacte >= 0) return exacte;
  const i = urls.findIndex((u) => {
    try {
      return new URL(u).origin === origine;
    } catch {
      return false;
    }
  });
  return i >= 0 ? i : undefined;
}

/** Bytes of a base64url text (`applicationServerKey` of `GET /api/push/cle`). */
export function octetsBase64Url(b64: string): Uint8Array {
  const base64 = b64.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (b64.length % 4)) % 4);
  const bin = atob(base64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** Same bytes (key of an existing subscription against the key of the server). */
export function memesOctets(a: ArrayBuffer | Uint8Array | null | undefined, b: Uint8Array) {
  if (!a) return false;
  const x = a instanceof Uint8Array ? a : new Uint8Array(a);
  return x.length === b.length && x.every((v, i) => v === b[i]);
}

export type EtatNotifications = "non-pris-en-charge" | "refusee" | "active" | "desactivee";

/** State of the setting: what the browser allows, then whether this browser is subscribed. */
export function etatNotifications(e: {
  prisEnCharge: boolean;
  permission: NotificationPermission | null;
  abonne: boolean;
}): EtatNotifications {
  if (!e.prisEnCharge) return "non-pris-en-charge";
  if (e.permission === "denied") return "refusee";
  return e.abonne && e.permission === "granted" ? "active" : "desactivee";
}

export const LIBELLE_ETAT: Record<EtatNotifications, string> = {
  "non-pris-en-charge": "non pris en charge",
  refusee: "permission refusée",
  active: "activées",
  desactivee: "désactivées",
};
