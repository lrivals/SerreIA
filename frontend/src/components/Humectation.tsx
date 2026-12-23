// Leaf wetness (docs/22 L6): observations typed in the greenhouse, on the phone, and the
// humidity threshold they give for the zone, applied at the next publication.
import { Droplets, Sun, Trash2 } from "lucide-react";
import { useState } from "react";
import {
  useAppliquerHumectation,
  useCalibrationHumectation,
  useCreateHumectation,
  useDeleteHumectation,
  useHumectation,
} from "@/api/hooks";
import type { CalibrationHumectation } from "@/api/types";
import { ErrorBox } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/input";
import { fmtDateTime, fmtNum } from "@/lib/format";

const ETATS = { mouillee: "Feuilles mouillées", seche: "Feuilles sèches" } as const;
// Minutes before now, on the clock of the server (the phone's may differ).
const MOMENTS = [
  [0, "maintenant"],
  [15, "il y a 15 min"],
  [30, "il y a 30 min"],
  [60, "il y a 1 h"],
  [120, "il y a 2 h"],
] as const;

function Seuil({ c }: { c: CalibrationHumectation }) {
  const appliquer = useAppliquerHumectation();
  const manque = c.episodes_min - c.episodes_utilisables;
  return (
    <div className="text-sm">
      <p>
        Seuil de la zone : <strong>{fmtNum(c.actuel)} %</strong> d’humidité.
      </p>
      {c.recommande === null ? (
        <p className="text-muted-foreground">
          Encore {manque} {manque > 1 ? "épisodes" : "épisode"} (mouillées puis sèches) avant de
          pouvoir proposer un seuil.
          {c.episodes > c.episodes_utilisables &&
            ` ${c.episodes - c.episodes_utilisables} sans mesure d’humidité.`}
        </p>
      ) : c.recommande === c.actuel ? (
        <p className="text-muted-foreground">
          Confirmé par {c.episodes_utilisables} épisodes (erreur médiane{" "}
          {fmtNum(c.erreur_mediane_h)} h).
        </p>
      ) : (
        <div className="mt-1 flex flex-wrap items-center gap-2">
          <span>
            Seuil proposé : <strong>{c.recommande} %</strong> ({c.episodes_utilisables} épisodes,
            erreur médiane {fmtNum(c.erreur_mediane_h)} h){!c.fiable && ", à confirmer"}
          </span>
          <Button size="sm" disabled={appliquer.isPending} onClick={() => appliquer.mutate(c.zone)}>
            Appliquer
          </Button>
        </div>
      )}
      {appliquer.isSuccess && (
        <p role="status" className="text-muted-foreground">
          Enregistré. Le contrôleur le prendra à la prochaine publication de la configuration.
        </p>
      )}
      {appliquer.error && <ErrorBox error={appliquer.error} />}
    </div>
  );
}

export function Humectation({ zone }: { zone: string }) {
  const [minutes, setMinutes] = useState(0);
  const { data: observations, error } = useHumectation(zone);
  const { data: calibration } = useCalibrationHumectation(zone);
  const creer = useCreateHumectation();
  const supprimer = useDeleteHumectation();
  const noter = (etat: keyof typeof ETATS) =>
    creer.mutate({ zone, etat, il_y_a_min: minutes }, { onSuccess: () => setMinutes(0) });
  const erreur = error ?? creer.error ?? supprimer.error;
  return (
    <Card>
      <CardHeader title="Humectation des feuilles" />
      <CardBody className="flex flex-col gap-3">
        <p className="text-xs text-muted-foreground">
          Noter l’apparition des gouttelettes, puis le moment où presque tout le feuillage (80 %)
          est sec.
        </p>
        <Field label="Vu">
          <Select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
            {MOMENTS.map(([m, label]) => (
              <option key={m} value={m}>
                {label}
              </option>
            ))}
          </Select>
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={creer.isPending} onClick={() => noter("mouillee")}>
            <Droplets size={14} aria-hidden /> {ETATS.mouillee}
          </Button>
          <Button variant="outline" disabled={creer.isPending} onClick={() => noter("seche")}>
            <Sun size={14} aria-hidden /> {ETATS.seche}
          </Button>
        </div>
        {erreur && <ErrorBox error={erreur} />}
        {calibration && <Seuil c={calibration} />}
        {observations && observations.length > 0 && (
          <ul className="flex flex-col gap-1 text-sm" aria-label="Dernières observations">
            {observations.map((o) => (
              <li key={o.id} className="flex items-center justify-between gap-2">
                <span>
                  {ETATS[o.etat]} · {fmtDateTime(o.ts)}
                  {o.source === "agent" && (
                    <span className="text-muted-foreground"> · noté par l’agent</span>
                  )}
                </span>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`Supprimer l’observation du ${fmtDateTime(o.ts)}`}
                  disabled={supprimer.isPending}
                  onClick={() => supprimer.mutate(o.id)}
                >
                  <Trash2 size={14} aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}
