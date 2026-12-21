import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { Consommation as Conso, Recolte } from "@/api/types";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { Consommation } from "./Consommation";

const conso = (recolte: Conso["recolte"]): Conso => ({
  periode: "semaine",
  du: "2026-10-10",
  au: "2026-10-16",
  jour_en_cours: true,
  totaux: { kwh: 12, litres: 40, litres_circules: 0, ml: 0, cout: 3 },
  tarif_kwh: 0.25,
  actionneurs: {},
  par_jour: [],
  lumiere: [],
  recolte,
  note: "estimation",
  dli_cible: {},
  estime: true,
});

const recolte: Recolte = {
  id: 4,
  jour: "2026-10-15",
  plante_id: "tomate-1",
  zone: "z1",
  emplacement_id: "z1-A1",
  masse_g: 500,
  notes: null,
  ts: "2026-10-15T10:00:00+00:00",
};

const PAR_KG = { kwh: 24, mj: 86.4, litres: 80, ml: 0, cout: 6 };

function routes(extra: Record<string, unknown> = {}) {
  return mockApi({
    "/consommation": conso({ nombre: 1, kg: 0.5, par_kg: PAR_KG }),
    "/recoltes": [recolte],
    "/zones": [],
    "/plantes": [{ id: "tomate-1", emplacement: "z1-A1" }],
    ...extra,
  });
}

describe("Consommation : récoltes", () => {
  it("gives the consumption of the period per kg", async () => {
    const fetch = routes();
    renderWithProviders(<Consommation />);
    expect(await screen.findByText("0,5 kg")).toBeInTheDocument();
    expect(screen.getByText(/24 kWh \(86,4 MJ\), 80 L/)).toBeInTheDocument();
    expect(await screen.findByText("tomate-1")).toBeInTheDocument();
    const [{ url }] = appels(fetch, /recoltes$/);
    expect(url.searchParams.get("du")).toBe("2026-10-10");
    expect(url.searchParams.get("au")).toBe("2026-10-16");
  });

  it("shows no indicator without harvest", async () => {
    routes({
      "/consommation": conso({ nombre: 0, kg: 0, par_kg: null }),
      "/recoltes": [],
    });
    renderWithProviders(<Consommation />);
    expect(await screen.findByText("Aucune récolte sur la période.")).toBeInTheDocument();
  });

  it("records a harvest, today by default", async () => {
    const fetch = routes({ "POST /recoltes": () => json(recolte, 201) });
    renderWithProviders(<Consommation />);
    fireEvent.click(await screen.findByRole("button", { name: "Récolte" }));
    await screen.findByRole("option", { name: "tomate-1 (z1-A1)" });
    const bouton = screen.getByRole("button", { name: "Enregistrer" });
    fireEvent.click(bouton);
    expect(await screen.findByText("plante requise")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Plante/), { target: { value: "tomate-1" } });
    fireEvent.change(screen.getByLabelText(/Masse/), { target: { value: "250" } });
    fireEvent.click(bouton);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const post = appels(fetch, /recoltes$/).find(({ init }) => init?.body);
    expect(JSON.parse(String(post?.init?.body))).toEqual({
      plante_id: "tomate-1",
      masse_g: 250,
      jour: null,
      notes: null,
    });
  });

  it("deletes a harvest after confirmation", async () => {
    const fetch = routes({ "DELETE /recoltes/4": () => new Response(null, { status: 204 }) });
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    renderWithProviders(<Consommation />);
    const bouton = await screen.findByRole("button", { name: /Supprimer la récolte de tomate-1/ });
    fireEvent.click(bouton);
    expect(appels(fetch, /recoltes\/4$/)).toHaveLength(0);
    fireEvent.click(bouton);
    await waitFor(() => expect(appels(fetch, /recoltes\/4$/)).toHaveLength(1));
    confirm.mockRestore();
  });
});
