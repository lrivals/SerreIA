import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { EtalonnageSol as Etalonnage } from "@/api/types";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { EtalonnageSol } from "./EtalonnageSol";

const seche = {
  id: 1,
  sec: true,
  masse_kg: 3,
  sonde: null,
  ts: "2026-10-12T09:00:00+00:00",
  teneur: null,
};
const humide = { ...seche, id: 2, sec: false, masse_kg: 7.95, sonde: 70, teneur: 0.45 };
const eau_sol = {
  points: [
    [24, 0.22],
    [50, 0.35],
    [70, 0.45],
  ] as [number, number][],
  capacite: 0.45,
  teneur_10kpa: 0.25,
  eau_consommee_max: 0.3,
  drainage: 0.2,
  debit_l_h: null,
};
const etat = (e: Partial<Etalonnage> = {}): Etalonnage => ({
  emplacement: "z1-A1",
  volume_l: 11,
  sonde: 62,
  actuel: null,
  pesees: [],
  eau_sol: null,
  probleme: "peser d'abord le pot avec son substrat sec",
  ecart_max: null,
  fiable: false,
  ...e,
});
const corps = (fetch: ReturnType<typeof mockApi>, method: string, path: RegExp) =>
  appels(fetch, path)
    .filter((a) => a.init?.method === method)
    .map((a) => JSON.parse(String(a.init?.body)));

describe("EtalonnageSol", () => {
  it("asks for the dry pot first, without a probe value", async () => {
    const fetch = mockApi({ "/pesees": etat(), "POST /pesees": () => json(etat(), 201) });
    renderWithProviders(<EtalonnageSol emplacement="z1-A1" />);
    fireEvent.change(await screen.findByLabelText("Masse du pot sec (kg)"), {
      target: { value: "3" },
    });
    expect(screen.queryByLabelText("Sonde (%)")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Noter la pesée" }));
    await waitFor(() =>
      expect(corps(fetch, "POST", /pesees$/)).toEqual([
        { emplacement: "z1-A1", masse_kg: 3, sec: true },
      ]),
    );
  });

  it("leaves the probe value to the server, and says what is missing", async () => {
    const probleme = "il faut au moins deux pesées à des humidités différentes";
    const fetch = mockApi({
      "/pesees": etat({ pesees: [seche, humide], probleme }),
      "POST /pesees": () => json(etat(), 201),
    });
    renderWithProviders(<EtalonnageSol emplacement="z1-A1" />);
    expect(await screen.findByText(/Pas encore de courbe/)).toHaveTextContent(probleme);
    expect(screen.getByRole("list", { name: "Pesées" })).toHaveTextContent("eau 45 %");
    expect(screen.getByLabelText("Sonde (%)")).toHaveAttribute("placeholder", "lue : 62");
    expect(screen.queryByRole("button", { name: "Appliquer" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Masse (kg)"), { target: { value: "6.85" } });
    fireEvent.click(screen.getByRole("button", { name: "Noter la pesée" }));
    await waitFor(() =>
      expect(corps(fetch, "POST", /pesees$/)).toEqual([
        { emplacement: "z1-A1", masse_kg: 6.85, sec: false },
      ]),
    );
  });

  it("previews the settings, applies the curve and reminds of the publication", async () => {
    const pret = etat({ pesees: [seche, humide], eau_sol, probleme: null, fiable: true });
    const fetch = mockApi({
      "/pesees": pret,
      "POST /pesees/appliquer": { ...pret, actuel: eau_sol },
    });
    renderWithProviders(<EtalonnageSol emplacement="z1-A1" />);
    fireEvent.change(await screen.findByLabelText(/Eau à −10 kPa/), { target: { value: "25" } });
    fireEvent.change(screen.getByLabelText(/Débit du goutteur/), { target: { value: "30" } });
    await waitFor(() => {
      const params = appels(fetch, /pesees$/).at(-1)!.url.searchParams;
      expect(params.get("teneur_10kpa")).toBe("0.25");
      expect(params.get("debit_l_h")).toBe("30");
    });
    expect(screen.getByText(/Courbe sur 3 points/)).not.toHaveTextContent("à confirmer");
    fireEvent.click(screen.getByRole("button", { name: "Appliquer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("prochaine publication");
    expect(corps(fetch, "POST", /appliquer$/)).toEqual([
      { emplacement: "z1-A1", teneur_10kpa: 0.25, debit_l_h: 30 },
    ]);
  });

  it("deletes a weighing and removes the calibration in force", async () => {
    const vide = () => new Response(null, { status: 204 });
    const fetch = mockApi({
      "/pesees": etat({ pesees: [seche], actuel: eau_sol }),
      "DELETE /pesees/1": vide,
      "DELETE /pesees/etalonnage/z1-A1": vide,
    });
    renderWithProviders(<EtalonnageSol emplacement="z1-A1" />);
    fireEvent.click(await screen.findByRole("button", { name: /Supprimer la pesée/ }));
    await waitFor(() => expect(appels(fetch, /pesees\/1$/)).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "Retirer l’étalonnage" }));
    await waitFor(() => expect(appels(fetch, /etalonnage\/z1-A1$/)).toHaveLength(1));
  });

  it("needs the volume of the pot", async () => {
    const fetch = mockApi({
      "/pesees": etat({ volume_l: null, probleme: "volume du contenant inconnu" }),
      "PATCH /emplacements/z1-A1": {},
    });
    const bac = { id: 4, type: "bac", volume_l: null, materiau: "bois", drainage: true };
    renderWithProviders(<EtalonnageSol emplacement="z1-A1" contenant={bac} />);
    fireEvent.change(await screen.findByLabelText(/Volume de substrat/), {
      target: { value: "11" },
    });
    expect(screen.queryByRole("button", { name: "Noter la pesée" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Enregistrer" }));
    await waitFor(() =>
      expect(corps(fetch, "PATCH", /emplacements\/z1-A1$/)).toEqual([
        { contenant: { type: "bac", materiau: "bois", drainage: true, volume_l: 11 } },
      ]),
    );
  });
});
