// Bottom bar of the game view: the modes (build, live greenhouse, replay), the builder tools
// with undo / redo and publication, the replay controls, and the way back to the classic UI.
import { Link } from "react-router-dom";
import { BoutonPublier } from "@/components/ConfigPublication";
import type { Outil } from "../bus";
import type { useConstruction } from "../useConstruction";
import type { RejeuApi } from "../useRejeu";
import type { Mode } from "../useSceneJeu";
import { ControlesRejeu } from "./ControlesRejeu";

const OUTILS = [
  ["poser", "✋ Poser"],
  ["deplacer", "↔ Déplacer"],
  ["gomme", "🧽 Gomme"],
  ["zone", "▦ Zone"],
] as const;

export function BarreOutils({
  mode,
  setMode,
  lectureSeule,
  outil,
  setOutil,
  constr,
  rejeu,
}: {
  mode: Mode;
  setMode: (m: Mode) => void;
  lectureSeule: boolean;
  outil: Outil;
  setOutil: (o: Outil) => void;
  constr: Pick<
    ReturnType<typeof useConstruction>,
    "peutAnnuler" | "annuler" | "dernier" | "peutRetablir" | "retablir"
  >;
  rejeu: RejeuApi;
}) {
  return (
    <div className="px-bar px-font flex flex-wrap items-center gap-2 px-2 py-2 text-[9px]">
      {!lectureSeule && (
        <button
          className="px-btn"
          aria-pressed={mode === "construction"}
          onClick={() => setMode(mode === "construction" ? "vivant" : "construction")}
        >
          🔨 Construire
        </button>
      )}
      <button className="px-btn" aria-pressed={mode === "vivant"} onClick={() => setMode("vivant")}>
        ▶ Serre vivante
      </button>
      {!lectureSeule && (
        <button
          className="px-btn"
          aria-pressed={mode === "rejeu"}
          onClick={() => setMode(mode === "rejeu" ? "vivant" : "rejeu")}
        >
          ⏪ Rejouer
        </button>
      )}
      {mode === "construction" && (
        <>
          <span className="mx-1 opacity-50">|</span>
          {OUTILS.map(([k, l]) => (
            <button
              key={k}
              className="px-btn"
              aria-pressed={outil === k}
              onClick={() => setOutil(k)}
            >
              {l}
            </button>
          ))}
          <button
            className="px-btn"
            disabled={!constr.peutAnnuler}
            onClick={constr.annuler}
            title={constr.dernier ? `annuler : ${constr.dernier}` : undefined}
          >
            ↶ Annuler
          </button>
          <button className="px-btn" disabled={!constr.peutRetablir} onClick={constr.retablir}>
            ↷ Rétablir
          </button>
          <span className="ml-auto">
            <BoutonPublier />
          </span>
        </>
      )}
      {mode === "rejeu" && <ControlesRejeu rejeu={rejeu} />}
      <Link to="/tableau" className="px-btn ml-auto">
        Vue classique
      </Link>
    </div>
  );
}
