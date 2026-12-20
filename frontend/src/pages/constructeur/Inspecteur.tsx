// Inspector of the builder: the record of the selected emplacement, or a hint.
import type { EmplacementPlan } from "@/api/types";
import { FicheEmplacement } from "@/components/FicheEmplacement";

export function Inspecteur({
  emplacement,
  onClose,
}: {
  emplacement: EmplacementPlan | undefined;
  onClose: () => void;
}) {
  return emplacement ? (
    <FicheEmplacement key={emplacement.id} e={emplacement} onClose={onClose} />
  ) : (
    <p className="text-sm text-muted-foreground">
      Cliquer sur un emplacement pour ouvrir sa fiche.
    </p>
  );
}
