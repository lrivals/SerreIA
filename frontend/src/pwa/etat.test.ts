import { act, renderHook } from "@testing-library/react";
import { setToken } from "@/api/client";
import {
  ignorerMiseAJour,
  libelleCache,
  proposerMiseAJour,
  reinitialiserPwa,
  signalerReponse,
  usePwa,
  viderCacheApi,
} from "./etat";
import { CACHE_API, EN_TETE_CACHE } from "./regles";

afterEach(() => {
  act(reinitialiserPwa);
  vi.unstubAllGlobals();
});

describe("état de la PWA", () => {
  it("suit l'origine de la dernière lecture : cache puis réseau", () => {
    const { result } = renderHook(() => usePwa());
    const date = "Sun, 20 Dec 2026 09:30:00 GMT";
    act(() => signalerReponse(new Response("{}", { headers: { [EN_TETE_CACHE]: date } })));
    expect(result.current.cache).toBe(date);
    act(() => signalerReponse(new Response("{}")));
    expect(result.current.cache).toBeNull();
  });

  it("supporte une réponse simulée sans en-têtes", () => {
    signalerReponse({} as Response);
  });

  it("propose puis ignore une mise à jour", () => {
    const { result } = renderHook(() => usePwa());
    const appliquer = vi.fn();
    act(() => proposerMiseAJour(appliquer));
    result.current.mettreAJour!();
    expect(appliquer).toHaveBeenCalledOnce();
    act(() => ignorerMiseAJour());
    expect(result.current.mettreAJour).toBeNull();
  });
});

describe("libelleCache", () => {
  it("donne l'heure de la réponse", () => {
    const date = new Date(Date.now() - 5 * 60_000);
    const heure = date.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
    expect(libelleCache(date.toUTCString())).toBe(`Données en cache (réponse de ${heure}).`);
  });
  it("ajoute le jour d'une réponse ancienne", () => {
    expect(libelleCache(new Date(2026, 0, 3, 8, 5).toUTCString())).toMatch(/3 janv\..*08:05/);
  });
  it("sans date lisible", () => {
    expect(libelleCache("1")).toBe("Données en cache (hors ligne).");
  });
});

describe("viderCacheApi", () => {
  it("efface le cache de l'API à la connexion et à la déconnexion", async () => {
    const del = vi.fn().mockResolvedValue(true);
    vi.stubGlobal("caches", { delete: del });
    setToken("jeton");
    setToken(null);
    expect(del).toHaveBeenCalledTimes(2);
    expect(del).toHaveBeenCalledWith(CACHE_API);
  });
  it("sans Cache API ou stockage refusé", async () => {
    await viderCacheApi(); // jsdom : pas de `caches`
    vi.stubGlobal("caches", { delete: vi.fn().mockRejectedValue(new Error("refusé")) });
    await expect(viderCacheApi()).resolves.toBeUndefined();
  });
});
