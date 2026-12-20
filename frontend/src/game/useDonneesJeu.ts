// Data shown by the game view: the greenhouse read from the API (or the demonstration), with
// the actuator states and nodes received live since, or the state at the replay instant.
import { useMemo } from "react";
import type { Tableau, Tuile } from "@/api/types";
import type { Donnees } from "./monde";
import type { EtatsLive, NoeudsLive } from "./useLiveJeu";
import type { RejeuApi } from "./useRejeu";

/** What the merge needs from the replay. */
export type RejeuDonnees = Pick<RejeuApi, "actifs" | "valeur"> & {
  etat: Pick<RejeuApi["etat"], "actif" | "t">;
};

/** The data with the replay overrides (actuators on at that instant, air values of the
 * series), or else the live actuator states newer than the read ones and the node status. */
export function fusionnerDonnees(
  d: Donnees,
  rejeu: RejeuDonnees,
  etatsLive: EtatsLive,
  noeudsLive: NoeudsLive,
): Donnees {
  const actionneurs = d.actionneurs.map((a) => {
    if (rejeu.actifs)
      return {
        ...a,
        etat: {
          ts: new Date(rejeu.etat.t).toISOString(),
          action: rejeu.actifs.has(`${a.zone_id}:${a.type}`) ? "on" : "off",
          valeur: null,
        },
      };
    const l = etatsLive[`${a.zone_id}:${a.type}`];
    return l && (!a.etat || l.ts >= a.etat.ts) ? { ...a, etat: l } : a;
  });
  const tableaux = rejeu.etat.actif
    ? Object.fromEntries(
        Object.entries(d.tableaux).map(([z, t]) => [
          z,
          t && rejouerTableau(t, (type) => rejeu.valeur(z, type)),
        ]),
      )
    : d.tableaux;
  const noeuds = d.noeuds.map((n) => (noeudsLive[n.id] ? { ...n, status: noeudsLive[n.id] } : n));
  return { ...d, actionneurs, tableaux, noeuds };
}

export function useDonneesJeu(
  source: Donnees | null,
  rejeu: RejeuDonnees,
  etatsLive: EtatsLive,
  noeudsLive: NoeudsLive,
): Donnees | null {
  const cleActifs = rejeu.actifs && [...rejeu.actifs].join();
  const clePas = rejeu.etat.actif && Math.floor(rejeu.etat.t / 900_000);
  return useMemo(
    () => (source ? fusionnerDonnees(source, rejeu, etatsLive, noeudsLive) : null),
    // Recalcul seulement quand les actionneurs actifs changent ou par pas de 15 min en rejeu,
    // pas à chaque image du curseur (`rejeu` est un nouvel objet à chaque rendu).
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [source, etatsLive, noeudsLive, cleActifs, clePas],
  );
}

/** Dashboard of a zone at a replay instant: air values from the measured series. */
export function rejouerTableau(
  t: Tableau,
  valeur: (type: "humidite" | "temperature") => number | null,
): Tableau {
  return {
    ...t,
    mesures: t.mesures.map((m): Tuile => {
      if ((m.type !== "humidite" && m.type !== "temperature") || m.emplacement) return m;
      const v = valeur(m.type);
      if (v == null) return m;
      const statut = !m.plage ? "inconnu" : v < m.plage[0] || v > m.plage[1] ? "attention" : "ok";
      return { ...m, valeur: v, statut };
    }),
  };
}
