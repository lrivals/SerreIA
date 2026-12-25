// Subscription of this browser to the notifications of the critical alerts (docs/18 U6):
// permission, `PushManager.subscribe` with the VAPID key of the server, then the
// subscription sent to `POST /api/push/abonnements`. Needs the service worker (secure
// context: HTTPS or localhost; on iOS, the application installed on the home screen).
import { api } from "@/api/client";
import type { AbonnementPush, ClePush, EssaiPush } from "@/api/types";
import {
  etatNotifications,
  memesOctets,
  octetsBase64Url,
  type EtatNotifications,
} from "./notifications";

/** Web Push in this browser: service worker, PushManager and Notification. */
export function prisEnCharge(): boolean {
  return (
    typeof navigator !== "undefined" &&
    "serviceWorker" in navigator &&
    typeof window !== "undefined" &&
    "PushManager" in window &&
    "Notification" in window
  );
}

/** Registration of the service worker; undefined when there is none (development server,
 * insecure context). */
async function enregistrement(): Promise<ServiceWorkerRegistration | undefined> {
  if (!prisEnCharge()) return undefined;
  return navigator.serviceWorker.getRegistration();
}

async function abonnementCourant(): Promise<PushSubscription | null> {
  const reg = await enregistrement();
  return reg ? reg.pushManager.getSubscription() : null;
}

/** State of the setting in this browser. */
export async function lireEtat(): Promise<EtatNotifications> {
  const reg = await enregistrement();
  const sub = reg ? await reg.pushManager.getSubscription() : null;
  return etatNotifications({
    prisEnCharge: reg !== undefined,
    permission: prisEnCharge() ? Notification.permission : null,
    abonne: sub !== null,
  });
}

/** Ask the permission, subscribe with the key of the server (a subscription made with another
 * key is replaced) and give it to the server. */
export async function activer(): Promise<EtatNotifications> {
  const reg = await enregistrement();
  if (!reg) return "non-pris-en-charge";
  const permission = await Notification.requestPermission();
  if (permission !== "granted") return permission === "denied" ? "refusee" : "desactivee";
  const { cle } = await api<ClePush>("/push/cle");
  const applicationServerKey = octetsBase64Url(cle);
  let sub = await reg.pushManager.getSubscription();
  if (sub && !memesOctets(sub.options.applicationServerKey, applicationServerKey)) {
    await sub.unsubscribe();
    sub = null;
  }
  sub ??= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey });
  await api<AbonnementPush>("/push/abonnements", { body: sub.toJSON() });
  return "active";
}

/** Unsubscribe this browser, and tell the server. */
export async function desactiver(): Promise<EtatNotifications> {
  const sub = await abonnementCourant();
  if (sub) {
    const { endpoint } = sub;
    await sub.unsubscribe();
    await api<void>("/push/abonnements", { method: "DELETE", params: { endpoint } });
  }
  return lireEtat();
}

/** Test notification to this browser (`POST /api/push/test`). */
export async function essai(): Promise<EssaiPush> {
  const sub = await abonnementCourant();
  if (!sub) throw new Error("ce navigateur n'est pas abonné");
  return api<EssaiPush>("/push/test", { body: { endpoint: sub.endpoint } });
}
