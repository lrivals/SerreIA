import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { DecisionSummary, Tableau, Zone } from "@/api/types";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { Dashboard } from "./Dashboard";

const zones: Zone[] = [
  {
    id: "z1",
    serre_id: "s1",
    nom: "Tomates",
    cuve_id: null,
    jour_debut: "06:00",
    presence_autorisee: null,
    disposition: null,
  },
  {
    id: "z2",
    serre_id: "s1",
    nom: "Hydro",
    cuve_id: null,
    jour_debut: "06:00",
    presence_autorisee: null,
    disposition: null,
  },
];

const proposition: DecisionSummary = {
  id: "dec-1",
  ts: "2026-07-15T09:00:00Z",
  zone: "z1",
  emplacements: ["z1-A1"],
  niveau: "2",
  origine: "regles",
  regle: { id: "aeration.hr", version: 1 },
  type: "exceptionnelle",
  statut: "proposee",
  explication: "HR > 90 %",
  actions: ["proposee:ventilo on 600 s"],
  expire: "2026-07-15T11:00:00Z",
};

const tableau: Tableau = {
  zone: { id: "z1", nom: "Tomates" },
  jour: true,
  consignes: { recettes: ["tomate-standard"] },
  mesures: [
    {
      type: "temperature",
      emplacement: null,
      valeur: 23.46,
      unite: "°C",
      qualite: "ok",
      ts: "2026-07-15T10:00:00Z",
      plage: [18, 26],
      statut: "ok",
      points: [
        ["2026-07-15T09:00:00Z", 22],
        ["2026-07-15T10:00:00Z", 23.5],
      ],
    },
    {
      type: "humidite",
      emplacement: "z1-A1",
      valeur: 93,
      unite: "%",
      qualite: "suspecte",
      ts: "2026-07-15T10:00:00Z",
      plage: null,
      statut: "alerte",
      points: [],
    },
  ],
  actionneurs: [
    {
      id: "z1-ventilo",
      zone_id: "z1",
      type: "ventilo",
      noeud: "esp32-02",
      commande: "relais",
      puissance_w: 20,
      debit_l_h: null,
      debit_ml_min: null,
      ppfd_max: null,
      duree_max_s: null,
      parametres: null,
      disposition: null,
      etat: { ts: "2026-07-15T09:58:00Z", action: "on", valeur: null },
    },
    {
      id: "z1-led",
      zone_id: "z1",
      type: "led",
      noeud: "esp32-02",
      commande: "pwm",
      puissance_w: 60,
      debit_l_h: null,
      debit_ml_min: null,
      ppfd_max: 400,
      duree_max_s: null,
      parametres: null,
      disposition: null,
      etat: { ts: "2026-07-15T09:58:00Z", action: "pwm", valeur: 75 },
    },
    {
      id: "z1-chauffage",
      zone_id: "z1",
      type: "chauffage",
      noeud: "esp32-02",
      commande: "relais",
      puissance_w: 1500,
      debit_l_h: null,
      debit_ml_min: null,
      ppfd_max: null,
      duree_max_s: null,
      parametres: null,
      disposition: null,
      etat: null,
    },
  ],
  image: null,
  alertes: [
    {
      id: "al-1",
      ts: "2026-07-15T09:30:00Z",
      niveau: "critique",
      message: "Humidité au-dessus du seuil",
      source: "regles",
    },
  ],
  propositions: [proposition],
};

afterEach(() => vi.unstubAllGlobals());

test("tiles, actuators, alerts and proposals of the first zone", async () => {
  const fetch = mockApi({ "/zones": zones, "/zones/z1/tableau": tableau });
  renderWithProviders(<Dashboard />);

  expect(await screen.findByText("Jour (photopériode)")).toBeInTheDocument();
  expect(appels(fetch, /\/zones\/z1\/tableau$/)).toHaveLength(1);
  expect(screen.getByRole("tab", { name: "z1 · Tomates" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  expect(screen.getByText(/recettes : tomate-standard/)).toBeInTheDocument();

  const [temp, hr] = screen.getAllByTestId("tuile");
  expect(within(temp).getByText("T° air")).toBeInTheDocument();
  expect(within(temp).getByText("23,5")).toBeInTheDocument();
  expect(within(temp).getByText("consigne 18–26 °C")).toBeInTheDocument();
  expect(within(hr).getByText(/Humidité · z1-A1/)).toBeInTheDocument();
  expect(within(hr).getByText("pas de consigne")).toBeInTheDocument();
  expect(within(hr).getByText("suspecte")).toBeInTheDocument();

  expect(screen.getByText("Ventilation").parentElement).toHaveTextContent("on");
  expect(screen.getByText("LED").parentElement).toHaveTextContent("75 %");
  expect(screen.getByText("Chauffage").parentElement).toHaveTextContent("inconnu");
  expect(screen.getByText("Aucune image reçue.")).toBeInTheDocument();

  expect(screen.getByText("Propositions en attente (1)")).toBeInTheDocument();
  expect(screen.getByText("ventilo on 600 s")).toBeInTheDocument();
  expect(screen.getByText("Alertes actives (1)")).toBeInTheDocument();
  expect(screen.getByText("Humidité au-dessus du seuil")).toBeInTheDocument();
  expect(screen.getByText("critique")).toBeInTheDocument();
});

test("acknowledging an alert, then switching zone", async () => {
  const fetch = mockApi({
    "/zones": zones,
    "/zones/z1/tableau": tableau,
    "/zones/z2/tableau": {
      ...tableau,
      zone: { id: "z2", nom: "Hydro" },
      jour: false,
      consignes: null,
      alertes: [],
    },
    "POST /alertes/al-1/acquitter": { id: "al-1" },
  });
  renderWithProviders(<Dashboard />);

  fireEvent.click(await screen.findByTitle("Acquitter"));
  await waitFor(() => expect(appels(fetch, /\/alertes\/al-1\/acquitter$/)).toHaveLength(1));
  expect(appels(fetch, /\/acquitter$/)[0].init?.method).toBe("POST");
  // Le tableau est rechargé après l'acquittement.
  await waitFor(() => expect(appels(fetch, /\/zones\/z1\/tableau$/)).toHaveLength(2));

  fireEvent.click(screen.getByRole("tab", { name: "z2 · Hydro" }));
  expect(await screen.findByText("Nuit")).toBeInTheDocument();
  expect(screen.getByText("Aucune alerte.")).toBeInTheDocument();
});

test("a zone without data shows the empty states", async () => {
  mockApi({
    "/zones": zones,
    "/zones/z1/tableau": {
      ...tableau,
      mesures: [],
      actionneurs: [],
      alertes: [],
      propositions: [],
    },
  });
  renderWithProviders(<Dashboard />);

  expect(await screen.findByText("Aucune mesure sur les dernières 24 h.")).toBeInTheDocument();
  expect(screen.getByText("Rien à valider.")).toBeInTheDocument();
  expect(screen.getByText("Aucune alerte.")).toBeInTheDocument();
});

test("an error of the API is shown", async () => {
  mockApi({
    "/zones": zones,
    "/zones/z1/tableau": () => json({ detail: "zone inconnue : z1" }, 404),
  });
  renderWithProviders(<Dashboard />);
  expect(await screen.findByRole("alert")).toHaveTextContent("zone inconnue : z1");
});
