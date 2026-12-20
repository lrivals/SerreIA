// Dialogs opened by the builder gestures of the game view (docs/13 §4): new emplacement, plant,
// equipment or zone, and the confirmation of a removal.
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ErrorBox } from "@/components/common";
import { Dialog } from "@/components/ui/dialog";
import { NouvelEmplacement, NouvellePlante, NouvelleZone } from "@/pages/constructeur/Dialogues";
import type { Donnees } from "../monde";
import type { useConstruction } from "../useConstruction";
import { FormulaireEquipement } from "./FormulaireEquipement";

export function DialoguesConstruction({
  constr,
  donnees,
}: {
  constr: ReturnType<typeof useConstruction>;
  donnees: Pick<Donnees, "plans">;
}) {
  const qc = useQueryClient();
  const dialogue = constr.dialogue;
  const fermer = () => constr.setDialogue(null);
  switch (dialogue?.kind) {
    case "emplacement":
      return (
        <NouvelEmplacement
          zone={dialogue.zone}
          code={dialogue.code}
          rangee={dialogue.rangee}
          colonne={dialogue.colonne}
          contenant={dialogue.contenant}
          modeCulture={dialogue.mode as never}
          disposition={dialogue.disposition}
          onClose={fermer}
          onCreated={(e) => constr.cree(`poser ${e.id}`, `/emplacements/${e.id}`)}
        />
      );
    case "plante":
      return (
        <NouvellePlante
          emplacement={dialogue.emplacement}
          espece={dialogue.espece}
          onClose={fermer}
          onCreated={(p) => constr.planteCreee(p.id, dialogue.emplacement)}
        />
      );
    case "equipement":
      return (
        <FormulaireEquipement
          article={dialogue.article}
          zone={dialogue.zone}
          disposition={dialogue.disposition}
          emplacements={
            donnees.plans.find((p) => p.zone.id === dialogue.zone)?.emplacements.map((e) => e.id) ??
            []
          }
          onClose={fermer}
          onCreated={(c) =>
            constr.cree(
              `poser ${c.id}`,
              `/${c.genre === "camera" ? "cameras" : c.genre === "capteur" ? "capteurs" : "actionneurs"}/${encodeURIComponent(c.id)}`,
            )
          }
        />
      );
    case "zone":
      return (
        <NouvelleZone
          disposition={dialogue.disposition}
          onClose={fermer}
          onCreated={(id) => {
            constr.zoneCreee(id, dialogue.disposition);
            fermer();
            qc.invalidateQueries({ queryKey: ["zones"] });
          }}
        />
      );
    case "confirmer":
      return <Confirmation texte={dialogue.texte} executer={dialogue.executer} onClose={fermer} />;
    default:
      return null;
  }
}

function Confirmation({
  texte,
  executer,
  onClose,
}: {
  texte: string;
  executer: () => Promise<void>;
  onClose: () => void;
}) {
  const [erreur, setErreur] = useState<unknown>(null);
  const [enCours, setEnCours] = useState(false);
  return (
    <Dialog open onOpenChange={onClose} title="Confirmer">
      <p className="mb-3 text-sm">{texte}</p>
      {erreur ? <ErrorBox error={erreur} /> : null}
      <div className="mt-3 flex justify-end gap-2">
        <button className="px-btn px-font" onClick={onClose}>
          Annuler
        </button>
        <button
          className="px-btn px-font"
          disabled={enCours}
          onClick={async () => {
            setEnCours(true);
            try {
              await executer();
              onClose();
            } catch (e) {
              setErreur(e);
            } finally {
              setEnCours(false);
            }
          }}
        >
          Confirmer
        </button>
      </div>
    </Dialog>
  );
}
