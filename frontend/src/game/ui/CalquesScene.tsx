// Overlays drawn by React over the Phaser canvas: builder banner and message, the SerrePhone,
// the speech bubble of the selected object, and the zoom buttons.
import type { Actionneur, Consommation, EmplacementPlan } from "@/api/types";
import { BandeauCoherence } from "@/components/ConfigPublication";
import type { Bus } from "../bus";
import type { Donnees, Ref } from "../monde";
import { BulleDialogue } from "./BulleDialogue";
import { SerrePhone } from "./SerrePhone";

export function CalquesScene({
  bus,
  donnees,
  conso,
  lectureSeule,
  construction,
  message,
  phone,
  setPhone,
  reduire,
  setReduire,
  selection,
  setSelection,
  setFiche,
  setCommande,
  setJardinier,
}: {
  bus: Bus;
  donnees: Donnees;
  conso?: Consommation;
  lectureSeule: boolean;
  /** Builder mode: consistency banner and the message of the last gesture. */
  construction: boolean;
  message: string | null;
  phone: boolean;
  setPhone: (ouvert: boolean) => void;
  reduire: boolean;
  setReduire: (reduire: boolean) => void;
  selection: Ref | null;
  setSelection: (r: Ref | null) => void;
  setFiche: (e: EmplacementPlan) => void;
  setCommande: (a: Actionneur | null) => void;
  setJardinier: (j: { message: string }) => void;
}) {
  return (
    <>
      {construction && (
        <div className="absolute top-2 right-2 w-[min(420px,calc(100%-1rem))] text-sm">
          <BandeauCoherence />
          {message && (
            <div role="alert" className="px-panel px-font mb-2 p-1 text-[9px]">
              {message}
            </div>
          )}
        </div>
      )}
      {phone && (
        <div className="absolute top-2 right-2">
          <SerrePhone
            onFermer={() => setPhone(false)}
            reduire={reduire}
            onReduire={setReduire}
            onJardinier={() => {
              setPhone(false);
              setJardinier({ message: "" });
            }}
          />
        </div>
      )}
      {selection && (
        <div className="absolute bottom-16 left-1/2 -translate-x-1/2">
          <BulleDialogue
            cible={selection}
            donnees={donnees}
            conso={conso}
            reduire={reduire}
            lectureSeule={lectureSeule}
            onFermer={() => setSelection(null)}
            onFiche={lectureSeule ? undefined : setFiche}
            onAgent={lectureSeule ? undefined : (message) => setJardinier({ message })}
            onCommande={(id) => setCommande(donnees.actionneurs.find((a) => a.id === id) ?? null)}
          />
        </div>
      )}
      <div className="absolute right-2 bottom-2 flex flex-col gap-1">
        <button className="px-btn" onClick={() => bus.emit("camera:zoom", 1)} aria-label="Zoomer">
          +
        </button>
        <button
          className="px-btn"
          onClick={() => bus.emit("camera:zoom", -1)}
          aria-label="Dézoomer"
        >
          −
        </button>
      </div>
    </>
  );
}
