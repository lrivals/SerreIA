import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { appels, mockApi } from "@/test-utils";
import { Notifications } from "./Notifications";
import { octetsBase64Url } from "./notifications";

const CLE =
  "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8";
const ENDPOINT = "https://push.example.com/abc";

/** Browser with a service worker, PushManager and Notification; `permission` given by the
 * user at the request. */
function navigateur({
  permission = "default" as NotificationPermission,
  reponse = "granted" as NotificationPermission,
  abonne = false,
  cle = CLE,
  enregistre = true,
} = {}) {
  let sub: PushSubscription | null = null;
  const unsubscribe = vi.fn(async () => {
    sub = null;
    return true;
  });
  const creer = (key: string) =>
    ({
      endpoint: ENDPOINT,
      options: { applicationServerKey: octetsBase64Url(key).buffer, userVisibleOnly: true },
      unsubscribe,
      toJSON: () => ({
        endpoint: ENDPOINT,
        expirationTime: null,
        keys: { p256dh: "p", auth: "a" },
      }),
    }) as unknown as PushSubscription;
  if (abonne) sub = creer(cle);
  const subscribe = vi.fn(async (o: PushSubscriptionOptionsInit) => {
    expect(o.userVisibleOnly).toBe(true);
    sub = creer(CLE);
    return sub;
  });
  const reg = { pushManager: { getSubscription: async () => sub, subscribe } };
  const Notif = {
    permission,
    requestPermission: vi.fn(async () => {
      Notif.permission = reponse;
      return reponse;
    }),
  };
  vi.stubGlobal("Notification", Notif);
  vi.stubGlobal("PushManager", function PushManager() {});
  Object.defineProperty(navigator, "serviceWorker", {
    configurable: true,
    value: { getRegistration: async () => (enregistre ? reg : undefined) },
  });
  return { subscribe, unsubscribe, Notif };
}

afterEach(() => {
  vi.unstubAllGlobals();
  delete (navigator as { serviceWorker?: unknown }).serviceWorker;
});

const statut = () => screen.findByText(/^(activées|désactivées|permission refusée|non pris)/);

describe("Notifications", () => {
  it("non pris en charge sans service worker", async () => {
    render(<Notifications />);
    expect(await statut()).toHaveTextContent("non pris en charge");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByText(/HTTPS/)).toBeInTheDocument();
  });

  it("non pris en charge quand le service worker n'est pas enregistré", async () => {
    navigateur({ enregistre: false });
    render(<Notifications />);
    expect(await statut()).toHaveTextContent("non pris en charge");
  });

  it("active : permission, abonnement avec la clé du serveur, envoi au serveur", async () => {
    const b = navigateur();
    const fetch = mockApi({
      "/push/cle": { cle: CLE },
      "POST /push/abonnements": {
        endpoint: ENDPOINT,
        creation: "2026-12-25T10:00:00Z",
        nouveau: true,
      },
    });
    render(<Notifications />);
    expect(await statut()).toHaveTextContent("désactivées");
    await userEvent.click(screen.getByRole("button", { name: "Activer" }));
    expect(await screen.findByText("activées")).toBeInTheDocument();
    expect(b.Notif.requestPermission).toHaveBeenCalledOnce();
    const cle = b.subscribe.mock.calls[0][0].applicationServerKey as Uint8Array;
    expect(Array.from(cle)).toEqual(Array.from(octetsBase64Url(CLE)));
    const [post] = appels(fetch, /\/push\/abonnements$/);
    expect(JSON.parse(String(post.init?.body))).toEqual({
      endpoint: ENDPOINT,
      expirationTime: null,
      keys: { p256dh: "p", auth: "a" },
    });
    expect(screen.getByRole("button", { name: "Envoyer une notification d'essai" })).toBeEnabled();
  });

  it("permission refusée à la demande", async () => {
    const b = navigateur({ reponse: "denied" });
    const fetch = mockApi({});
    render(<Notifications />);
    await userEvent.click(await screen.findByRole("button", { name: "Activer" }));
    expect(await screen.findByText("permission refusée")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Permission refusée.");
    expect(b.subscribe).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("permission déjà refusée : pas de bouton, l'aide des réglages", async () => {
    navigateur({ permission: "denied" });
    render(<Notifications />);
    expect(await statut()).toHaveTextContent("permission refusée");
    expect(screen.getByText(/réglages du navigateur/)).toBeInTheDocument();
  });

  it("un abonnement fait avec une autre clé est remplacé", async () => {
    const autre =
      "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4";
    const b = navigateur({ permission: "default", abonne: true, cle: autre });
    mockApi({ "/push/cle": { cle: CLE }, "POST /push/abonnements": { nouveau: true } });
    render(<Notifications />);
    await userEvent.click(await screen.findByRole("button", { name: "Activer" }));
    await screen.findByText("activées");
    expect(b.unsubscribe).toHaveBeenCalledOnce();
    expect(b.subscribe).toHaveBeenCalledOnce();
  });

  it("désactive : désabonnement et suppression sur le serveur", async () => {
    const b = navigateur({ permission: "granted", abonne: true });
    const fetch = mockApi({ "DELETE /push/abonnements": new Response(null, { status: 204 }) });
    render(<Notifications />);
    expect(await statut()).toHaveTextContent("activées");
    await userEvent.click(screen.getByRole("button", { name: "Désactiver" }));
    expect(await screen.findByText("désactivées")).toBeInTheDocument();
    expect(b.unsubscribe).toHaveBeenCalledOnce();
    const [del] = appels(fetch, /\/push\/abonnements$/);
    expect(del.init?.method).toBe("DELETE");
    expect(del.url.searchParams.get("endpoint")).toBe(ENDPOINT);
  });

  it("notification d'essai : envoyée, refusée, ou abonnement expiré", async () => {
    navigateur({ permission: "granted", abonne: true });
    let reponse: unknown = { ok: true, statut: 201, erreur: null, supprime: false };
    const fetch = mockApi({ "POST /push/test": () => reponse });
    render(<Notifications />);
    const bouton = await screen.findByRole("button", { name: "Envoyer une notification d'essai" });
    await userEvent.click(bouton);
    expect(await screen.findByText("Notification d'essai envoyée.")).toBeInTheDocument();
    expect(JSON.parse(String(appels(fetch, /\/push\/test$/)[0].init?.body))).toEqual({
      endpoint: ENDPOINT,
    });
    reponse = { ok: false, statut: 403, erreur: "HTTP 403", supprime: false };
    await userEvent.click(bouton);
    expect(await screen.findByText("Envoi refusé : HTTP 403")).toBeInTheDocument();
    reponse = { ok: false, statut: 410, erreur: "HTTP 410", supprime: true };
    await userEvent.click(bouton);
    expect(await screen.findByText(/Abonnement expiré/)).toBeInTheDocument();
  });

  it("affiche l'erreur du serveur", async () => {
    navigateur();
    mockApi({
      "/push/cle": new Response(JSON.stringify({ detail: "notifications désactivées" }), {
        status: 503,
      }),
    });
    render(<Notifications />);
    await userEvent.click(await screen.findByRole("button", { name: "Activer" }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent("notifications désactivées"),
    );
    expect(screen.getByRole("status")).toHaveClass("text-bad");
  });
});
