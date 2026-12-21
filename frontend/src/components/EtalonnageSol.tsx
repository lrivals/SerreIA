// Calibration of a soil probe by weighing its pot (docs/22 L10, docs/09 §5): the weighings are
// typed over several days, next to the scales; the curve is applied at the next publication.
import { Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import {
  useAppliquerEtalonnageSol,
  useCreatePesee,
  useDeletePesee,
  useEtalonnageSol,
  useRetirerEtalonnageSol,
  useUpdateEmplacement,
} from "@/api/hooks";
import type { EmplacementPlan, EtalonnageSol as Etalonnage } from "@/api/types";
import { ErrorBox, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { fmtDateTime, fmtNum } from "@/lib/format";

/** A typed number, `undefined` when empty or not a number. */
const nombre = (v: string) => (v.trim() && Number.isFinite(Number(v)) ? Number(v) : undefined);
const pct = (v: number) => `${fmtNum(100 * v, 0)} %`;

type Contenant = EmplacementPlan["contenant"];

/** Without the volume of the container, a mass of water says nothing. */
function Volume({ emplacement, contenant }: { emplacement: string; contenant: Contenant }) {
  const modifier = useUpdateEmplacement();
  const [volume, setVolume] = useState("");
  const envoyer = (ev: FormEvent) => {
    ev.preventDefault();
    const { type = "pot", materiau = null, drainage = null } = contenant ?? {};
    modifier.mutate({
      id: emplacement,
      contenant: { type, materiau, drainage, volume_l: nombre(volume) },
    });
  };
  return (
    <form className="flex flex-wrap items-end gap-2" onSubmit={envoyer}>
      <Field label="Volume de substrat du pot (L)" className="w-48">
        <Input
          type="number"
          step="any"
          min={0.1}
          required
          value={volume}
          onChange={(ev) => setVolume(ev.target.value)}
        />
      </Field>
      <Button type="submit" disabled={modifier.isPending}>
        Enregistrer
      </Button>
      {modifier.error && <ErrorBox error={modifier.error} />}
    </form>
  );
}

function NouvellePesee({ e }: { e: Etalonnage }) {
  const creer = useCreatePesee();
  const [masse, setMasse] = useState("");
  const [sonde, setSonde] = useState("");
  const sec = !e.pesees.some((p) => p.sec);
  const envoyer = (ev: FormEvent) => {
    ev.preventDefault();
    const masse_kg = nombre(masse);
    if (masse_kg === undefined) return;
    creer.mutate(
      { emplacement: e.emplacement, masse_kg, sec, ...(sec ? {} : { sonde: nombre(sonde) }) },
      {
        onSuccess: () => {
          setMasse("");
          setSonde("");
        },
      },
    );
  };
  return (
    <form className="flex flex-col gap-2" onSubmit={envoyer}>
      <p className="text-xs text-muted-foreground">
        {sec
          ? "1. Peser le pot avec son substrat sec, sans eau."
          : "2. Arroser à saturation, laisser drainer 1 à 2 h, peser. Puis peser encore deux ou trois fois pendant le séchage."}
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <Field label={sec ? "Masse du pot sec (kg)" : "Masse (kg)"} className="w-40">
          <Input
            type="number"
            step="any"
            min={0}
            required
            value={masse}
            onChange={(ev) => setMasse(ev.target.value)}
          />
        </Field>
        {!sec && (
          <Field label="Sonde (%)" className="w-40">
            <Input
              type="number"
              step="any"
              min={0}
              max={100}
              required={e.sonde === null}
              placeholder={e.sonde === null ? "muette" : `lue : ${fmtNum(e.sonde)}`}
              value={sonde}
              onChange={(ev) => setSonde(ev.target.value)}
            />
          </Field>
        )}
        <Button type="submit" disabled={creer.isPending}>
          Noter la pesée
        </Button>
      </div>
      {creer.error && <ErrorBox error={creer.error} />}
    </form>
  );
}

function Pesees({ e }: { e: Etalonnage }) {
  const supprimer = useDeletePesee();
  if (!e.pesees.length) return null;
  return (
    <>
      <ul className="flex flex-col gap-1" aria-label="Pesées">
        {e.pesees.map((p) => (
          <li key={p.id} className="flex items-center justify-between gap-2">
            <span>
              {fmtDateTime(p.ts)} · {fmtNum(p.masse_kg, 2)} kg
              {p.sec
                ? " · substrat sec"
                : ` · sonde ${fmtNum(p.sonde)} %${p.teneur === null ? "" : ` · eau ${pct(p.teneur)}`}`}
            </span>
            <Button
              size="icon"
              variant="ghost"
              aria-label={`Supprimer la pesée du ${fmtDateTime(p.ts)}, ${fmtNum(p.masse_kg, 2)} kg`}
              disabled={supprimer.isPending}
              onClick={() => supprimer.mutate(p.id)}
            >
              <Trash2 size={14} aria-hidden />
            </Button>
          </li>
        ))}
      </ul>
      {supprimer.error && <ErrorBox error={supprimer.error} />}
    </>
  );
}

export function EtalonnageSol({
  emplacement,
  contenant = null,
}: {
  emplacement: string;
  contenant?: Contenant;
}) {
  // Typed as text; empty: the value in force. The water contents are typed in %.
  const [teneur, setTeneur] = useState("");
  const [debit, setDebit] = useState("");
  const t = nombre(teneur);
  const reglages = {
    teneur_10kpa: t === undefined ? undefined : t / 100,
    debit_l_h: nombre(debit),
  };
  const { data: e, error } = useEtalonnageSol(emplacement, reglages);
  const appliquer = useAppliquerEtalonnageSol();
  const retirer = useRetirerEtalonnageSol();
  if (error && !e) return <ErrorBox error={error} />;
  if (!e) return <Loading />;
  const actuel = e.actuel;
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p>
        {actuel
          ? `Étalonnée : le pot retient ${pct(actuel.capacite)} d’eau, l’arrosage part quand ${pct(
              actuel.eau_consommee_max ?? 0.3,
            )} de l’eau disponible est consommée.`
          : "Non étalonnée : l’arrosage part sous le minimum de la recette, pour une durée fixe."}
      </p>
      {e.volume_l === null ? (
        <Volume emplacement={emplacement} contenant={contenant} />
      ) : (
        <NouvellePesee e={e} />
      )}
      <Pesees e={e} />
      {e.pesees.some((p) => !p.sec) && (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <Field label="Eau à −10 kPa (% du volume)">
            <Input
              type="number"
              step="any"
              min={1}
              max={99}
              placeholder={actuel ? fmtNum(100 * actuel.teneur_10kpa) : "fiche du substrat"}
              value={teneur}
              onChange={(ev) => setTeneur(ev.target.value)}
            />
          </Field>
          <Field label="Débit du goutteur (L/h)">
            <Input
              type="number"
              step="any"
              min={0}
              placeholder={actuel?.debit_l_h ? fmtNum(actuel.debit_l_h) : "part égale de la pompe"}
              value={debit}
              onChange={(ev) => setDebit(ev.target.value)}
            />
          </Field>
        </div>
      )}
      {error && <ErrorBox error={error} />}
      {e.probleme !== null && e.volume_l !== null && e.pesees.length > 0 && (
        <p className="text-muted-foreground">Pas encore de courbe : {e.probleme}.</p>
      )}
      {e.eau_sol && (
        <p>
          Courbe sur {e.eau_sol.points.length} points, capacité{" "}
          <strong>{pct(e.eau_sol.capacite)}</strong>
          {!e.fiable &&
            (e.eau_sol.points.length < 3
              ? ", à confirmer par une troisième pesée"
              : `, à confirmer : une pesée s’en écarte de ${fmtNum(100 * (e.ecart_max ?? 0))} points`)}
          .
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {e.eau_sol && (
          <Button
            size="sm"
            disabled={appliquer.isPending || !!error}
            onClick={() => appliquer.mutate({ emplacement, ...reglages })}
          >
            Appliquer
          </Button>
        )}
        {actuel && (
          <Button
            size="sm"
            variant="outline"
            disabled={retirer.isPending}
            onClick={() => retirer.mutate(emplacement)}
          >
            Retirer l’étalonnage
          </Button>
        )}
      </div>
      {(appliquer.isSuccess || retirer.isSuccess) && (
        <p role="status" className="text-muted-foreground">
          Enregistré. Le contrôleur le prendra à la prochaine publication de la configuration.
        </p>
      )}
      {(appliquer.error ?? retirer.error) && <ErrorBox error={appliquer.error ?? retirer.error} />}
    </div>
  );
}
