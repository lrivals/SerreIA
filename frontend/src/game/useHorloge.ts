// Clock of the game view: local time of the greenhouse (refreshed every 30 s), or the replay
// clock while a replay plays.
import { useEffect, useState } from "react";
import type { Rejeu } from "./useRejeu";

/** Hour (decimal) and label of an instant in the time zone of the greenhouse. */
export function heureLocale(ts: number, fuseau: string): { heure: number; libelle: string } {
  try {
    const parts = new Intl.DateTimeFormat("fr-FR", {
      timeZone: fuseau,
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(new Date(ts));
    const h = Number(parts.find((p) => p.type === "hour")?.value ?? 12);
    const m = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
    return {
      heure: h + m / 60,
      libelle: `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`,
    };
  } catch {
    const d = new Date(ts);
    return { heure: d.getHours() + d.getMinutes() / 60, libelle: d.toTimeString().slice(0, 5) };
  }
}

export function useHorloge(fuseau: string, rejeu: Pick<Rejeu, "actif" | "chrono" | "t">) {
  const [maintenant, setMaintenant] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setMaintenant(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, []);
  const instant = rejeu.actif && rejeu.chrono ? rejeu.t : maintenant;
  return heureLocale(instant, fuseau);
}
