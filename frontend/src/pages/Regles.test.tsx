import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { EtatRegles, VersionRegles } from "@/api/types";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { Regles } from "./Regles";

const etat = (extra: Partial<EtatRegles> = {}): EtatRegles => ({
  document: "regles",
  brouillon: "classe_conf_min: 0.6\n",
  brouillon_ts: null,
  reference: "classe_conf_min: 0.6\n",
  de: "v1",
  version: 1,
  hors_editeur: false,
  modifie: false,
  ...extra,
});

const versions: VersionRegles[] = [
  { version: 1, ts: "2026-12-20T09:00:00+00:00", sha256: "ab", config_version: 7 },
];

function routes(extra: Record<string, unknown> = {}) {
  return mockApi({
    "/regles/regles": etat(),
    "/regles/regles/versions": versions,
    "/regles/recettes": etat({
      document: "recettes",
      brouillon: "tomate: {}\n",
      reference: "tomate: {}\n",
      de: "base",
      hors_editeur: true,
    }),
    "/regles/recettes/versions": [],
    "PUT /regles/regles/brouillon": (_: URL, init: RequestInit | undefined) =>
      etat({ brouillon: JSON.parse(String(init?.body)).contenu, modifie: true }),
    ...extra,
  });
}

const editeur = () => screen.findByRole("textbox", { name: /Contenu YAML/ });

describe("Regles", () => {
  it("shows the draft and checks the typed text", async () => {
    const fetch = routes({
      "POST /regles/regles/verifier": {
        valide: false,
        erreurs: ["classe_conf_min : Input should be less than or equal to 1"],
        avertissements: ["document vide : seuils par défaut"],
      },
    });
    renderWithProviders(<Regles />);
    const zone = await editeur();
    expect(zone).toHaveValue("classe_conf_min: 0.6\n");
    expect(await screen.findByText("v1")).toBeInTheDocument();
    expect(screen.getByText("configuration v7")).toBeInTheDocument();

    fireEvent.change(zone, { target: { value: "classe_conf_min: 2\n" } });
    expect(screen.getByText("non enregistré")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Vérifier/ }));
    expect(await screen.findByText(/1 erreur\(s\) : publication impossible/)).toBeInTheDocument();
    expect(screen.getByText(/less than or equal to 1/)).toBeInTheDocument();
    expect(screen.getByText("document vide : seuils par défaut")).toBeInTheDocument();
    const [call] = appels(fetch, /verifier$/);
    expect(JSON.parse(String(call.init?.body))).toEqual({ contenu: "classe_conf_min: 2\n" });
  });

  it("saves the draft before the diff", async () => {
    const fetch = routes({
      "/regles/regles/diff": {
        de: "v1",
        a: "brouillon",
        identique: false,
        diff: "--- v1\n+++ brouillon\n@@ -1 +1 @@\n-classe_conf_min: 0.6\n+classe_conf_min: 0.7\n",
      },
    });
    renderWithProviders(<Regles />);
    fireEvent.change(await editeur(), { target: { value: "classe_conf_min: 0.7\n" } });
    fireEvent.click(screen.getByRole("button", { name: /Voir le diff/ }));
    expect(await screen.findByText("+classe_conf_min: 0.7")).toBeInTheDocument();
    expect(screen.getByLabelText("Différences v1 → brouillon")).toBeInTheDocument();
    const [put] = appels(fetch, /brouillon$/);
    expect(put.init?.method).toBe("PUT");
  });

  it("shows a refused publication, then a published one", async () => {
    let refus = true;
    routes({
      "POST /regles/regles/publier": () =>
        refus
          ? json({ detail: "publication refusée, 1 erreur(s) : recapture_s : doit être > 0" }, 422)
          : {
              document: "regles",
              version: 2,
              nouvelle: true,
              config_version: 8,
              avertissements: ["vision.decision : absent"],
              fichier: "data/serre_config/serre_config_v8.yaml",
              installee: null,
              rsync: null,
            },
    });
    renderWithProviders(<Regles />);
    await editeur();
    fireEvent.click(screen.getByRole("button", { name: /Publier/ }));
    expect(await screen.findByText(/publication refusée, 1 erreur/)).toBeInTheDocument();
    refus = false;
    fireEvent.click(screen.getByRole("button", { name: /Publier/ }));
    expect(await screen.findByText(/v2 publiée, configuration v8/)).toBeInTheDocument();
    expect(screen.getByText("vision.decision : absent")).toBeInTheDocument();
  });

  it("loads a published version into the editor", async () => {
    routes({
      "/regles/regles/versions/1": { ...versions[0], contenu: "recapture_s: 1800\n" },
    });
    renderWithProviders(<Regles />);
    fireEvent.click(await screen.findByRole("button", { name: "Charger v1 dans l'éditeur" }));
    await waitFor(async () => expect(await editeur()).toHaveValue("recapture_s: 1800\n"));
  });

  it("edits the recipes in their own tab", async () => {
    routes();
    renderWithProviders(<Regles />);
    await editeur();
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Recettes" }), { button: 0 });
    await waitFor(async () => expect(await editeur()).toHaveValue("tomate: {}\n"));
    expect(screen.getByText(/modifiées par le constructeur/)).toBeInTheDocument();
    expect(screen.getByText(/recettes de la base/)).toBeInTheDocument();
    expect(screen.getByText(/Aucune version publiée/)).toBeInTheDocument();
  });
});
