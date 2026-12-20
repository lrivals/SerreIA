import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Camera, EmplacementPlan, Recette, Zone, ZonePlan } from "@/api/types";
import { glisserClavier, placer } from "@/test-dnd";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { Constructeur } from "./Constructeur";

const zone: Zone = {
  id: "z1",
  serre_id: "s1",
  nom: "Tomates",
  cuve_id: null,
  jour_debut: "06:00",
  presence_autorisee: null,
  disposition: null,
};

const emp = (code: string, rangee: number, colonne: number): EmplacementPlan => ({
  id: `z1-${code}`,
  zone_id: "z1",
  code,
  mode_culture: "terre",
  rangee,
  colonne,
  contenant_id: null,
  contenant: null,
  disposition: null,
  capteurs: [],
  cameras: [],
  vision: null,
  plante: null,
});

const plan: ZonePlan = { zone, emplacements: [emp("A1", 1, 1), emp("A2", 1, 2)], cameras: [] };

const recettes: Recette[] = [
  { id: "tomate-standard", espece: "tomate", stades: { croissance: {}, floraison: {} } },
  { id: "basilic-standard", espece: "basilic", stades: { semis: {} } },
];

const cameras: Camera[] = [
  {
    id: "cam-01",
    zone_id: "z1",
    disposition: null,
    regions: [
      { emplacement_id: "z1-A1", bbox: [0, 0, 0.5, 0.5] },
      { emplacement_id: "z1-A2", bbox: null },
    ],
    derniere_image: null,
  },
];

const api = (extra: Record<string, unknown> = {}) =>
  mockApi({
    "/zones": [zone],
    "/zones/z1/plan": plan,
    "/cameras": cameras,
    "/recettes": recettes,
    "/config/coherence": { valide: true, erreurs: [], avertissements: [] },
    ...extra,
  });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("plan, palette and cameras of the first zone", async () => {
  api();
  renderWithProviders(<Constructeur />);

  expect(
    await screen.findByRole("heading", { name: "Constructeur · Tomates" }),
  ).toBeInTheDocument();
  expect(screen.getByTestId("emplacement-z1-A1")).toBeInTheDocument();
  // Palette : une entrée par espèce des recettes, triées.
  expect(screen.getByTestId("palette-basilic")).toBeInTheDocument();
  expect(screen.getByTestId("palette-tomate")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /cam-01 · 1\/2 régions/ })).toBeInTheDocument();
  expect(screen.getByText("Cliquer sur un emplacement pour ouvrir sa fiche.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument(); // configuration cohérente
});

test("dropping a species on an emplacement plants it with its recipe", async () => {
  const fetch = api({ "POST /plantes": { id: "tomate-2", emplacement: "z1-A2" } });
  renderWithProviders(<Constructeur />);

  placer({
    "emplacement-z1-A1": [0, 0, 100, 90],
    "emplacement-z1-A2": [110, 0, 100, 90],
    "palette-tomate": [150, 300, 80, 32],
  });
  await screen.findByTestId("emplacement-z1-A2");
  // Au clavier : la tomate de la palette, flèche vers le haut (A2, le plus proche), Espace.
  await glisserClavier(screen.getByTestId("palette-tomate"), ["ArrowUp"]);

  const dialog = await screen.findByRole("dialog", { name: "Nouvelle plante sur z1-A2" });
  expect(within(dialog).getByLabelText("Espèce")).toHaveValue("tomate");
  expect(within(dialog).getByLabelText("Recette")).toHaveValue("tomate-standard");
  expect(within(dialog).getByLabelText("Stade")).toHaveValue("croissance");
  fireEvent.click(within(dialog).getByRole("button", { name: "Planter" }));

  await waitFor(() => expect(appels(fetch, /\/plantes$/)).toHaveLength(1));
  const { init } = appels(fetch, /\/plantes$/)[0];
  expect(init?.method).toBe("POST");
  expect(JSON.parse(String(init?.body))).toMatchObject({
    espece: "tomate",
    recette_id: "tomate-standard",
    stade: "croissance",
    emplacement: "z1-A2",
    prioritaire: false,
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

test("a new emplacement with an invalid code is refused before the API", async () => {
  const fetch = api({ "POST /emplacements": { id: "z1-B1" } });
  renderWithProviders(<Constructeur />);

  fireEvent.click(await screen.findByRole("button", { name: "Créer l'emplacement B1" }));
  const dialog = await screen.findByRole("dialog", { name: "Nouvel emplacement dans z1" });
  const code = within(dialog).getByLabelText("Code");
  expect(code).toHaveValue("B1");

  fireEvent.change(code, { target: { value: "B 1" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Créer" }));
  expect(await within(dialog).findByText("lettres et chiffres, ex. B3")).toBeInTheDocument();
  expect(appels(fetch, /\/emplacements$/)).toHaveLength(0);

  fireEvent.change(code, { target: { value: "B1" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Créer" }));
  await waitFor(() => expect(appels(fetch, /\/emplacements$/)).toHaveLength(1));
  expect(JSON.parse(String(appels(fetch, /\/emplacements$/)[0].init?.body))).toMatchObject({
    zone_id: "z1",
    code: "B1",
    rangee: 2,
    colonne: 1,
    contenant: { type: "pot", volume_l: null, materiau: null },
  });
});

test("an invalid configuration and an unknown zone are reported", async () => {
  api({
    "/config/coherence": {
      valide: false,
      erreurs: ["z1-ventilo : nœud esp32-09 inconnu"],
      avertissements: [],
    },
    "/zones/z1/plan": () => json({ detail: "zone inconnue : z1" }, 404),
  });
  renderWithProviders(<Constructeur />);

  expect(await screen.findByText(/zone inconnue : z1/)).toBeInTheDocument();
  expect(await screen.findByText(/publication impossible/)).toBeInTheDocument();
  expect(screen.getByText(/nœud esp32-09 inconnu/)).toBeInTheDocument();
  expect(screen.queryByTestId("emplacement-z1-A1")).not.toBeInTheDocument();
});
