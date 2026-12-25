import {
  etatNotifications,
  fenetreACibler,
  ICONE,
  lireNotification,
  memesOctets,
  octetsBase64Url,
  PAGE_DEFAUT,
  urlCible,
} from "./notifications";

const ORIGINE = "https://serre.local:8443";

describe("lireNotification", () => {
  it("lit le contenu envoyé par le serveur", () => {
    const n = lireNotification(
      JSON.stringify({
        titre: "Alerte critique, zone z1",
        corps: "z1 : gel",
        zone: "z1",
        url: "/tableau?zone=z1",
        tag: "abc123",
      }),
    );
    expect(n.titre).toBe("Alerte critique, zone z1");
    expect(n.options).toEqual({
      body: "z1 : gel",
      tag: "abc123",
      icon: ICONE,
      badge: ICONE,
      lang: "fr",
      data: { url: "/tableau?zone=z1" },
    });
  });

  it("affiche quand même une notification d'un contenu illisible", () => {
    for (const charge of [null, undefined, "", "pas du json", "[1, 2]", '{"titre": 3}']) {
      const n = lireNotification(charge);
      expect(n.titre).toBe("SerreIA : alerte critique");
      expect(n.options.body).toMatch(/tableau de bord/);
      expect(n.options.tag).toBe("serreia-alerte");
      expect(n.options.data.url).toBe(PAGE_DEFAUT);
    }
  });
});

describe("urlCible", () => {
  it("ouvre la page de la notification sur ce site", () => {
    expect(urlCible({ url: "/tableau?zone=z2" }, ORIGINE)).toBe(`${ORIGINE}/tableau?zone=z2`);
    expect(urlCible({ url: `${ORIGINE}/systeme` }, ORIGINE)).toBe(`${ORIGINE}/systeme`);
  });

  it("jamais un autre site, sinon le tableau de bord", () => {
    const defaut = `${ORIGINE}${PAGE_DEFAUT}`;
    expect(urlCible({ url: "https://ailleurs.example/x" }, ORIGINE)).toBe(defaut);
    expect(urlCible({ url: "//ailleurs.example/x" }, ORIGINE)).toBe(defaut);
    expect(urlCible({ url: "javascript:alert(1)" }, ORIGINE)).toBe(defaut);
    expect(urlCible({ url: 3 }, ORIGINE)).toBe(defaut);
    expect(urlCible(null, ORIGINE)).toBe(defaut);
    expect(urlCible("texte", ORIGINE)).toBe(defaut);
  });
});

describe("fenetreACibler", () => {
  const cible = `${ORIGINE}/tableau?zone=z1`;
  it("préfère la fenêtre déjà sur la page, puis une fenêtre du site", () => {
    expect(fenetreACibler([`${ORIGINE}/systeme`, cible], cible)).toBe(1);
    expect(fenetreACibler(["https://ailleurs.example/", `${ORIGINE}/agent`], cible)).toBe(1);
  });
  it("aucune fenêtre du site : en ouvrir une", () => {
    expect(fenetreACibler([], cible)).toBeUndefined();
    expect(fenetreACibler(["https://ailleurs.example/", "pas une url"], cible)).toBeUndefined();
  });
});

describe("octetsBase64Url", () => {
  it("décode la clé publique du serveur (base64url sans remplissage)", () => {
    const cle =
      "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8";
    const o = octetsBase64Url(cle);
    expect(o.length).toBe(65);
    expect(o[0]).toBe(4);
    expect(Array.from(octetsBase64Url("-_8"))).toEqual([0xfb, 0xff]);
  });
  it("compare deux clés", () => {
    const a = octetsBase64Url("AQID");
    expect(memesOctets(a.buffer, a)).toBe(true);
    expect(memesOctets(new Uint8Array([1, 2, 3]), a)).toBe(true);
    expect(memesOctets(new Uint8Array([1, 2]), a)).toBe(false);
    expect(memesOctets(new Uint8Array([1, 2, 4]), a)).toBe(false);
    expect(memesOctets(null, a)).toBe(false);
  });
});

describe("etatNotifications", () => {
  it("non pris en charge, refusée, activée, désactivée", () => {
    const e = (prisEnCharge: boolean, permission: NotificationPermission | null, abonne: boolean) =>
      etatNotifications({ prisEnCharge, permission, abonne });
    expect(e(false, null, false)).toBe("non-pris-en-charge");
    expect(e(true, "denied", true)).toBe("refusee");
    expect(e(true, "granted", true)).toBe("active");
    expect(e(true, "granted", false)).toBe("desactivee");
    expect(e(true, "default", false)).toBe("desactivee");
    expect(e(true, "default", true)).toBe("desactivee");
  });
});
