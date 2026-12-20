// State of the builder page: zone and selected emplacement in the URL (`?zone=…&emplacement=…`),
// the plan, cameras and species of the zone, and the dialog waiting for an answer.
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useCameras, useDeplacerPlante, usePlan, useRecettes } from "@/api/hooks";
import { useZoneParam } from "@/components/ZoneTabs";

export type Pending =
  | { kind: "plante"; emplacement: string; espece: string }
  | { kind: "emplacement"; code: string; rangee?: number; colonne?: number }
  | { kind: "zone" }
  | { kind: "regions"; camera: string }
  | null;

export function useConstructeur() {
  const [params, setParams] = useSearchParams();
  const zone = useZoneParam(params.get("zone"));
  const selected = params.get("emplacement");
  const { data: plan, isLoading, error } = usePlan(zone);
  const { data: cameras } = useCameras(zone);
  const { data: recettes } = useRecettes();
  const deplacer = useDeplacerPlante();
  const [pending, setPending] = useState<Pending>(() =>
    params.get("regions") ? { kind: "regions", camera: params.get("regions")! } : null,
  );
  const [autre, setAutre] = useState("");

  const especes = useMemo(
    () => [...new Set((recettes ?? []).map((r) => r.espece))].sort(),
    [recettes],
  );
  const select = (emplacement: string | null) => {
    const next: Record<string, string> = zone ? { zone } : {};
    if (emplacement) next.emplacement = emplacement;
    setParams(next);
  };
  /** Another zone (none: the first one), without a selected emplacement. */
  const choisirZone = (z?: string) => setParams(z ? { zone: z } : {});
  const current = plan?.emplacements.find((e) => e.id === selected);

  return {
    zone,
    selected,
    plan,
    isLoading,
    error,
    cameras,
    deplacer,
    especes,
    autre,
    setAutre,
    pending,
    setPending,
    select,
    choisirZone,
    current,
  };
}
