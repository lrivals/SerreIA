// Live events of the game view (docs/13 §5): the objects change at once (actuator states,
// online nodes), the gardener's tasks come afterwards. Also plays the events of a demonstration
// in a loop, and drops the "to validate" tasks of decisions no longer proposed.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLive, type LiveEvent } from "@/live/LiveProvider";
import type { Bus } from "./bus";
import { groupeCapteurs, type Donnees } from "./monde";
import { tachesDe, type Contexte, type FileTaches } from "./tasks/fileTaches";

export type EtatsLive = Record<string, { action: string; valeur: number | null; ts: string }>;
export type NoeudsLive = Record<string, "online" | "offline">;

export function useLiveJeu({
  bus,
  file,
  donnees,
  demo,
  ecoute,
}: {
  bus: Bus;
  file: FileTaches;
  /** Data of the greenhouse (ids of actuators, cameras, sensors; proposed decisions). */
  donnees: Donnees | null;
  /** Events of a demonstration, played in a loop instead of the live feed. */
  demo?: { t: number; evenement: LiveEvent }[];
  /** Listen to the live feed (not in a demonstration nor during a replay). */
  ecoute: boolean;
}) {
  const live = useLive();
  const [etatsLive, setEtatsLive] = useState<EtatsLive>({});
  const [noeudsLive, setNoeudsLive] = useState<NoeudsLive>({});

  const ref = useRef(donnees);
  ref.current = donnees;
  const contexte: Contexte = useMemo(
    () => ({
      actionneur: (zone, type) =>
        ref.current?.actionneurs.find((a) => a.zone_id === zone && a.type === type)?.id ?? null,
      emplacementsCamera: (camera) =>
        ref.current?.cameras.find((c) => c.id === camera)?.regions.map((r) => r.emplacement_id) ??
        [],
      capteurNoeud: (noeud) =>
        groupeCapteurs(ref.current?.capteurs ?? []).find((g) =>
          g.canaux.some((c) => c.noeud === noeud),
        )?.id ?? null,
    }),
    [],
  );
  const recevoir = useCallback(
    (e: LiveEvent, ts = Date.now()) => {
      if (e.kind === "etat" && e.zone && e.subject) {
        const p = e.payload as { action: string; valeur?: number | null; ts?: string };
        setEtatsLive((s) => ({
          ...s,
          [`${e.zone}:${e.subject}`]: {
            action: p.action,
            valeur: p.valeur ?? null,
            ts: p.ts ?? new Date(ts).toISOString(),
          },
        }));
      }
      if (e.kind === "status" && e.subject && (e.payload === "online" || e.payload === "offline"))
        setNoeudsLive((s) => ({ ...s, [e.subject!]: e.payload as "online" | "offline" }));
      for (const t of tachesDe(e, contexte, Date.now())) file.ajouter(t);
      bus.emit("live:evenement", { evenement: e, ts });
    },
    [bus, contexte, file],
  );
  useEffect(() => {
    if (!ecoute) return;
    return live.subscribe((e) => recevoir(e));
  }, [live, recevoir, ecoute]);
  // demonstration: the events of the file, in a loop
  useEffect(() => {
    if (!demo?.length) return;
    const duree = Math.max(...demo.map((x) => x.t)) + 20;
    const timers: number[] = [];
    const cycle = () => {
      setEtatsLive({});
      setNoeudsLive({});
      for (const x of demo) timers.push(window.setTimeout(() => recevoir(x.evenement), x.t * 1000));
      timers.push(window.setTimeout(cycle, duree * 1000));
    };
    cycle();
    return () => timers.forEach(window.clearTimeout);
  }, [demo, recevoir]);

  // a decision validated or rejected: its "to validate" task is no longer needed
  const propositions = donnees?.propositions.map((p) => p.id).join();
  useEffect(() => {
    if (propositions === undefined) return;
    const restantes = new Set(ref.current?.propositions.map((p) => p.explication));
    file.retirer(
      (t) =>
        t.action === "noter" && t.persistante && ![...restantes].some((x) => t.texte.includes(x)),
    );
  }, [propositions, file]);

  return { recevoir, etatsLive, noeudsLive, connecte: live.connected };
}
