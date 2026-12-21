import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Capteur } from "@/api/types";
import { appels, mockApi, renderWithProviders } from "@/test-utils";
import { Equipements } from "./Equipements";

const capteur = (id: string, extra: Partial<Capteur>): Capteur => ({
  id,
  materiel: null,
  noeud: "esp32-01",
  zone: "z1",
  type: "temperature",
  emplacement: null,
  modele: null,
  cuve_id: null,
  etalonnage: null,
  plage_min: null,
  plage_max: null,
  disposition: null,
  emplacements_couverts: ["z1-A1", "z1-A2"],
  derniere_mesure: null,
  etalonnage_echeance: null,
  etalonnage_en_retard: false,
  ...extra,
});

const capteurs = [
  capteur("t", { materiel: "sht41-z1" }),
  capteur("h", { materiel: "sht41-z1", type: "humidite" }),
  capteur("co2", { materiel: "scd41-z1", type: "co2", emplacements_couverts: ["z1-A1"] }),
  capteur("sol", {
    materiel: "sol-z1-A1",
    type: "humidite_sol",
    emplacement: "z1-A1",
    emplacements_couverts: ["z1-A1"],
  }),
];

const routes = {
  "/zones": [],
  "/capteurs": capteurs,
  "/zones/z1/plan": { zone: {}, emplacements: [{ id: "z1-A1" }, { id: "z1-A2" }], cameras: [] },
  "PATCH /capteurs/t": capteurs[0],
  "PATCH /capteurs/h": capteurs[1],
  "PATCH /capteurs/co2": capteurs[2],
};

const corps = (fetch: ReturnType<typeof mockApi>) =>
  appels(fetch, /\/capteurs\/./).map(({ init }) => JSON.parse(String(init!.body)));

const ouvrir = async (id: string) => {
  fireEvent.click(await screen.findByRole("button", { name: `Modifier ${id}` }));
  return screen.findByRole("dialog");
};

const enregistrer = async (dialog: HTMLElement) => {
  fireEvent.click(within(dialog).getByRole("button", { name: "Enregistrer" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
};

afterEach(() => vi.unstubAllGlobals());

test("from the whole zone to a list, on every channel of the device", async () => {
  const fetch = mockApi(routes);
  renderWithProviders(<Equipements />);
  const dialog = await ouvrir("sht41-z1");
  const zone = await within(dialog).findByRole("checkbox", { name: /toute la zone/ });
  expect(zone).toBeChecked();
  expect(within(dialog).queryByRole("checkbox", { name: "z1-A2" })).not.toBeInTheDocument();

  fireEvent.click(zone);
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "z1-A2" }));
  await enregistrer(dialog);
  expect(corps(fetch).map((b) => b.emplacements_couverts)).toEqual([["z1-A1"], ["z1-A1"]]);
});

test("from a list back to the whole zone (null)", async () => {
  const fetch = mockApi(routes);
  renderWithProviders(<Equipements />);
  const dialog = await ouvrir("scd41-z1");
  expect(await within(dialog).findByRole("checkbox", { name: "z1-A1" })).toBeChecked();
  expect(within(dialog).getByRole("checkbox", { name: "z1-A2" })).not.toBeChecked();

  fireEvent.click(within(dialog).getByRole("checkbox", { name: /toute la zone/ }));
  await enregistrer(dialog);
  expect(corps(fetch).map((b) => b.emplacements_couverts)).toEqual([null]);
});

test("another field alone leaves the coverage as it is", async () => {
  const fetch = mockApi(routes);
  renderWithProviders(<Equipements />);
  const dialog = await ouvrir("scd41-z1");
  await within(dialog).findByRole("checkbox", { name: "z1-A1" });
  fireEvent.change(within(dialog).getByLabelText("Modèle"), { target: { value: "SCD41" } });
  await enregistrer(dialog);
  const [body] = corps(fetch);
  expect(body.modele).toBe("SCD41");
  expect(body).not.toHaveProperty("emplacements_couverts");
});

test("a soil probe keeps its own emplacement: nothing to choose", async () => {
  const fetch = mockApi(routes);
  renderWithProviders(<Equipements />);
  const dialog = await ouvrir("sol-z1-A1");
  expect(within(dialog).queryByRole("checkbox")).not.toBeInTheDocument();
  expect(appels(fetch, /\/plan$/)).toHaveLength(0);
});
