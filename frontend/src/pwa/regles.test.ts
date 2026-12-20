import {
  API_MAX_ENTREES,
  apiEnCache,
  DELAI_RESEAU_S,
  EN_TETE_CACHE,
  marquerCache,
  NAVIGATION_EXCLUE,
  reponseACacher,
} from "./regles";

const ORIGINE = "http://serre.local:8000";
const url = (chemin: string) => new URL(chemin, ORIGINE);
const enCache = (chemin: string, methode = "GET") => apiEnCache(url(chemin), methode, ORIGINE);

describe("apiEnCache", () => {
  it("garde les lectures de l'API", () => {
    expect(enCache("/api/zones")).toBe(true);
    expect(enCache("/api/zones/z1/tableau")).toBe(true);
    expect(enCache("/api/mesures?zone=z1&depuis=2026-12-20")).toBe(true);
    expect(enCache("/api/decisions/d-42", "get")).toBe(true);
  });

  it("ne garde jamais une écriture", () => {
    for (const m of ["POST", "PUT", "PATCH", "DELETE", "HEAD"])
      expect(enCache("/api/zones", m)).toBe(false);
  });

  it("laisse la session, les captures, la santé et l'horloge au réseau", () => {
    expect(enCache("/api/auth")).toBe(false);
    expect(enCache("/api/auth/login")).toBe(false);
    expect(enCache("/api/images/abc")).toBe(false);
    expect(enCache("/api/health")).toBe(false);
    expect(enCache("/api/horloge")).toBe(false);
    expect(enCache("/api/authentique")).toBe(true); // préfixe, pas sous-chaîne
  });

  it("ne garde pas une URL qui porte le jeton", () => {
    expect(enCache("/api/zones?jeton=secret")).toBe(false);
  });

  it("ignore ce qui n'est pas l'API de cette origine", () => {
    expect(enCache("/tableau")).toBe(false);
    expect(enCache("/apiculture")).toBe(false);
    expect(enCache("/ws/live")).toBe(false);
    expect(apiEnCache(new URL("http://ailleurs/api/zones"), "GET", ORIGINE)).toBe(false);
  });

  it("borne le cache", () => {
    expect(DELAI_RESEAU_S).toBeGreaterThanOrEqual(3);
    expect(DELAI_RESEAU_S).toBeLessThanOrEqual(4);
    expect(API_MAX_ENTREES).toBeGreaterThan(0);
  });
});

describe("NAVIGATION_EXCLUE", () => {
  const exclue = (chemin: string) => NAVIGATION_EXCLUE.some((r) => r.test(chemin));
  it("laisse l'API, le WebSocket et la documentation au serveur", () => {
    for (const p of [
      "/api",
      "/api/zones",
      "/ws/live",
      "/docs",
      "/docs/oauth2-redirect",
      "/openapi.json",
      "/redoc",
      "/healthz",
      "/metrics",
    ])
      expect(exclue(p)).toBe(true);
  });
  it("sert index.html pour les pages de l'application", () => {
    for (const p of ["/", "/tableau", "/decisions/d-1", "/jeu", "/systeme", "/documents", "/wsx"])
      expect(exclue(p)).toBe(false);
  });
});

describe("reponseACacher", () => {
  const rep = (status: number, headers: Record<string, string> = {}) =>
    new Response(status === 204 ? null : "{}", {
      status,
      headers: { "Content-Type": "application/json", ...headers },
    });
  it("garde un 200 en JSON", () => {
    expect(reponseACacher(rep(200))).toBe(true);
    expect(reponseACacher(rep(200, { "Content-Type": "application/json; charset=utf-8" }))).toBe(
      true,
    );
  });
  it("refuse les erreurs, dont 401 et 503", () => {
    for (const s of [204, 401, 403, 404, 500, 503]) expect(reponseACacher(rep(s))).toBe(false);
  });
  it("refuse un flux, une image et no-store", () => {
    expect(reponseACacher(rep(200, { "Content-Type": "text/event-stream" }))).toBe(false);
    expect(reponseACacher(rep(200, { "Content-Type": "image/jpeg" }))).toBe(false);
    expect(reponseACacher(rep(200, { "Cache-Control": "private, no-store" }))).toBe(false);
  });
});

describe("marquerCache", () => {
  it("ajoute la date de la réponse et garde le corps", async () => {
    const date = "Sun, 20 Dec 2026 09:30:00 GMT";
    const r = marquerCache(
      new Response('{"a":1}', {
        status: 200,
        headers: { Date: date, "Content-Type": "application/json" },
      }),
    );
    expect(r.headers.get(EN_TETE_CACHE)).toBe(date);
    expect(r.headers.get("Content-Type")).toBe("application/json");
    expect(await r.json()).toEqual({ a: 1 });
  });
  it("marque 1 sans date", () => {
    expect(marquerCache(new Response("{}")).headers.get(EN_TETE_CACHE)).toBe("1");
  });
});
