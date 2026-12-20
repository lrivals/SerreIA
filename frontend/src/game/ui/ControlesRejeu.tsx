// Controls of the replay (docs/13 §5), in the bottom bar: period, speed, play / pause, the
// instant slider and the number of decisions of the period.
import type { RejeuApi } from "../useRejeu";

export function ControlesRejeu({
  rejeu,
}: {
  rejeu: Pick<RejeuApi, "etat" | "setPeriode" | "setVitesse" | "setLecture" | "aller">;
}) {
  const { etat } = rejeu;
  return (
    <>
      <span className="mx-1 opacity-50">|</span>
      {(["24h", "7j"] as const).map((p) => (
        <button
          key={p}
          className="px-btn"
          aria-pressed={etat.periode === p}
          onClick={() => rejeu.setPeriode(p)}
        >
          {p === "24h" ? "24 h" : "7 j"}
        </button>
      ))}
      {([60, 600] as const).map((v) => (
        <button
          key={v}
          className="px-btn"
          aria-pressed={etat.vitesse === v}
          onClick={() => rejeu.setVitesse(v)}
        >
          ×{v}
        </button>
      ))}
      <button className="px-btn" onClick={() => rejeu.setLecture(!etat.lecture)}>
        {etat.lecture ? "⏸ Pause" : "▶ Lecture"}
      </button>
      {etat.chrono && (
        <input
          type="range"
          className="min-w-40 flex-1"
          min={etat.chrono.debut}
          max={etat.chrono.fin}
          value={etat.t}
          onChange={(e) => rejeu.aller(Number(e.target.value))}
          aria-label="Instant du rejeu"
        />
      )}
      {etat.chargement && <span>chargement…</span>}
      {etat.chrono && (
        <span>
          {etat.chrono.evenements.filter((e) => e.evenement.kind === "decision").length} décisions
        </span>
      )}
    </>
  );
}
