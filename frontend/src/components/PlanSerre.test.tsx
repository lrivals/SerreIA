import { fireEvent, render, screen } from "@testing-library/react";
import type { EmplacementPlan } from "@/api/types";
import { glisserPointeur, placer } from "@/test-dnd";
import { GlisserDeposer } from "./GlisserDeposer";
import { PlanSerre } from "./PlanSerre";

const emp = (code: string, rangee: number, colonne: number, plante = false): EmplacementPlan => ({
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
  plante: plante
    ? {
        id: "tomate-1",
        espece: "tomate",
        variete: null,
        date_semis: null,
        date_plantation: null,
        stade: "floraison",
        recette_id: "tomate-standard",
        etat_sante: "a_surveiller",
        prioritaire: false,
        notes: null,
        depuis: "2026-10-01T00:00:00+00:00",
      }
    : null,
});

afterEach(() => vi.restoreAllMocks());

test("grid, creation cells, move of a plant", async () => {
  const actions = {
    onSelect: vi.fn(),
    onDropEspece: vi.fn(),
    onMovePlante: vi.fn(),
    onCreateAt: vi.fn(),
  };
  placer({ "emplacement-z1-A1": [0, 0, 100, 90], "emplacement-z1-A2": [110, 0, 100, 90] });
  render(
    <GlisserDeposer>
      <PlanSerre emplacements={[emp("A1", 1, 1, true), emp("A2", 1, 2)]} {...actions} />
    </GlisserDeposer>,
  );

  expect(screen.getByText("tomate")).toBeInTheDocument();
  expect(screen.getByTitle("à surveiller")).toBeInTheDocument();
  // 2 rows × 3 columns: 2 emplacements, 4 "+" cells.
  expect(screen.getAllByRole("button", { name: /Créer l'emplacement/ })).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "Créer l'emplacement B2" }));
  expect(actions.onCreateAt).toHaveBeenCalledWith("B2", 2, 2);

  fireEvent.click(screen.getByTestId("emplacement-z1-A1"));
  expect(actions.onSelect).toHaveBeenCalledWith("z1-A1");

  // Only the occupied emplacement has a handle; the plant is dragged onto the empty one.
  expect(screen.getAllByRole("button", { name: /Déplacer/ })).toHaveLength(1);
  await glisserPointeur(screen.getByTestId("emplacement-z1-A1"), [50, 45], [160, 45]);
  expect(actions.onMovePlante).toHaveBeenCalledWith("tomate-1", "z1-A2");
  expect(actions.onDropEspece).not.toHaveBeenCalled();
});
