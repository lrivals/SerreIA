import { render, screen } from "@testing-library/react";
import type { EmplacementPlan } from "@/api/types";
import { mockApi, renderWithProviders } from "@/test-utils";
import { Inspecteur } from "./Inspecteur";

afterEach(() => vi.unstubAllGlobals());

describe("Inspecteur", () => {
  it("a hint without a selected emplacement", () => {
    render(<Inspecteur emplacement={undefined} onClose={() => undefined} />);
    expect(
      screen.getByText("Cliquer sur un emplacement pour ouvrir sa fiche."),
    ).toBeInTheDocument();
  });

  it("the record of the selected emplacement", () => {
    mockApi({});
    const e = {
      id: "z1-A1",
      zone_id: "z1",
      code: "A1",
      mode_culture: "terre",
      rangee: 1,
      colonne: 1,
      contenant_id: null,
      contenant: null,
      disposition: null,
      capteurs: [],
      cameras: [],
      vision: null,
      plante: null,
    } satisfies EmplacementPlan;
    renderWithProviders(<Inspecteur emplacement={e} onClose={() => undefined} />);
    expect(screen.getAllByText(/z1-A1/).length).toBeGreaterThan(0);
    expect(
      screen.queryByText("Cliquer sur un emplacement pour ouvrir sa fiche."),
    ).not.toBeInTheDocument();
  });
});
