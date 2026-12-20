// Side panel of the game view in builder mode: the inventory of the selected zone.
import type { Donnees } from "../monde";
import { Inventaire } from "./Inventaire";

export function PanneauLateral({
  donnees,
  zone,
  onZone,
  onGlisser,
}: {
  donnees: Pick<Donnees, "zones" | "plans">;
  /** Zone chosen in the inventory (null: the first one). */
  zone: string | null;
  onZone: (zone: string) => void;
  onGlisser: () => void;
}) {
  return (
    <div className="overflow-y-auto bg-[#2f3b2a] p-2">
      <Inventaire
        zones={donnees.zones}
        plans={donnees.plans}
        zone={zone ?? donnees.zones[0]?.id ?? null}
        onZone={onZone}
        onGlisser={onGlisser}
      />
    </div>
  );
}
