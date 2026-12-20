import { render, screen } from "@testing-library/react";
import { useState } from "react";
import type { EmplacementPlan } from "@/api/types";
import { Palette } from "@/pages/constructeur/Palette";
import { glisserClavier, glisserDoigt, glisserPointeur, placer } from "@/test-dnd";
import { GlisserDeposer } from "./GlisserDeposer";
import { PlanSerre } from "./PlanSerre";

const emp = (code: string, colonne: number, plante = false): EmplacementPlan => ({
  id: `z1-${code}`,
  zone_id: "z1",
  code,
  mode_culture: "terre",
  rangee: 1,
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
        etat_sante: "sain",
        prioritaire: false,
        notes: null,
        depuis: "2026-10-01T00:00:00+00:00",
      }
    : null,
});

// One row A1 (tomato) | A2 | A3, the palette below.
const RECTS = {
  "emplacement-z1-A1": [0, 0, 100, 90],
  "emplacement-z1-A2": [110, 0, 100, 90],
  "emplacement-z1-A3": [220, 0, 100, 90],
  "palette-basilic": [0, 200, 80, 32],
} as const satisfies Record<string, [number, number, number, number]>;

function Page(actions: { onDropEspece: () => void; onMovePlante: () => void }) {
  const [autre, setAutre] = useState("");
  return (
    <GlisserDeposer>
      <PlanSerre
        emplacements={[emp("A1", 1, true), emp("A2", 2), emp("A3", 3)]}
        onSelect={vi.fn()}
        onCreateAt={vi.fn()}
        {...actions}
      />
      <Palette especes={["basilic"]} autre={autre} onAutre={setAutre} />
    </GlisserDeposer>
  );
}

function monter() {
  const actions = { onDropEspece: vi.fn(), onMovePlante: vi.fn() };
  render(<Page {...actions} />);
  return actions;
}

beforeEach(() => {
  placer({ ...RECTS });
});
afterEach(() => vi.restoreAllMocks());

describe("glisser-déposer du constructeur", () => {
  it("clavier : une espèce de la palette vers le premier emplacement libre, avec annonces", async () => {
    const { onDropEspece, onMovePlante } = monter();
    const basilic = screen.getByTestId("palette-basilic");
    expect(basilic).toHaveAttribute("aria-roledescription", "élément à glisser");
    expect(document.body).toHaveTextContent(/Espace ou Entrée pour prendre l'élément/);

    // Hors du plan, la première flèche va à l'emplacement libre le plus proche (A2).
    await glisserClavier(basilic, ["ArrowUp"]);
    expect(onDropEspece).toHaveBeenCalledWith("z1-A2", "basilic");
    expect(onMovePlante).not.toHaveBeenCalled();
    expect(document.body).toHaveTextContent("l'espèce basilic déposée sur A2.");
  });

  it("clavier : la poignée déplace la plante, Échap annule", async () => {
    const { onDropEspece, onMovePlante } = monter();
    const poignee = screen.getByRole("button", { name: "Déplacer tomate (A1)" });

    await glisserClavier(poignee, ["ArrowRight", "ArrowRight"], "Escape");
    expect(onMovePlante).not.toHaveBeenCalled();
    expect(document.body).toHaveTextContent("Déplacement de la plante tomate de z1-A1 annulé.");

    // Deux fois à droite : A2 puis A3 (A1, occupé, n'est pas une cible).
    await glisserClavier(poignee, ["ArrowRight", "ArrowRight"]);
    expect(onMovePlante).toHaveBeenCalledWith("tomate-1", "z1-A3");
    expect(onDropEspece).not.toHaveBeenCalled();
  });

  it("souris : glisser une espèce, puis une plante, sur un emplacement libre", async () => {
    const { onDropEspece, onMovePlante } = monter();
    await glisserPointeur(screen.getByTestId("palette-basilic"), [40, 216], [270, 45]);
    expect(onDropEspece).toHaveBeenCalledWith("z1-A3", "basilic");

    await glisserPointeur(screen.getByTestId("emplacement-z1-A1"), [50, 45], [160, 45]);
    expect(onMovePlante).toHaveBeenCalledWith("tomate-1", "z1-A2");
  });

  it("souris : relâché hors d'un emplacement libre, rien ne change", async () => {
    const { onDropEspece, onMovePlante } = monter();
    // Sur A1, occupé.
    await glisserPointeur(screen.getByTestId("palette-basilic"), [40, 216], [50, 45]);
    // Un clic sans mouvement n'est pas un glisser.
    await glisserPointeur(screen.getByTestId("emplacement-z1-A1"), [50, 45], [52, 46]);
    expect(onDropEspece).not.toHaveBeenCalled();
    expect(onMovePlante).not.toHaveBeenCalled();
    expect(document.body).toHaveTextContent(/relâchée hors d'un emplacement libre/);
  });

  it("le doigt ne passe pas par le capteur de la souris (appui long du capteur tactile)", async () => {
    const { onDropEspece } = monter();
    await glisserPointeur(screen.getByTestId("palette-basilic"), [40, 216], [270, 45], "touch");
    expect(onDropEspece).not.toHaveBeenCalled();
  });

  it("doigt : appui long puis glisser dépose ; un balayage rapide laisse la page défiler", async () => {
    const { onDropEspece, onMovePlante } = monter();
    // Balayage sans appui long : rien n'est pris.
    await glisserDoigt(screen.getByTestId("palette-basilic"), [40, 216], [270, 45], 0);
    expect(onDropEspece).not.toHaveBeenCalled();

    await glisserDoigt(screen.getByTestId("palette-basilic"), [40, 216], [270, 45]);
    expect(onDropEspece).toHaveBeenCalledWith("z1-A3", "basilic");

    await glisserDoigt(screen.getByTestId("emplacement-z1-A1"), [50, 45], [160, 45]);
    expect(onMovePlante).toHaveBeenCalledWith("tomate-1", "z1-A2");
  });
});
