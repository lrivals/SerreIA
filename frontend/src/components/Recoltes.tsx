// Harvests (docs/22 L15): typed here, listed, and the consumption of the period per kg.
import { zodResolver } from "@hookform/resolvers/zod";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { useCreateRecolte, useDeleteRecolte, usePlantes, useRecoltes } from "@/api/hooks";
import type { Consommation } from "@/api/types";
import { ErrorBox } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { Table, Td, Th } from "@/components/ui/table";
import { fmtDay, fmtNum } from "@/lib/format";
import { recolteSchema } from "@/lib/formulaires";

type RecolteForm = z.input<typeof recolteSchema>;

function NouvelleRecolte({ zone, onClose }: { zone?: string; onClose: () => void }) {
  const { data: plantes } = usePlantes({ actives: true, zone });
  const create = useCreateRecolte();
  const { register, handleSubmit, formState } = useForm<RecolteForm>({
    resolver: zodResolver(recolteSchema),
  });
  // Empty date: today for the server, whose clock is the greenhouse's (docs/12, /horloge).
  const submit = (f: RecolteForm) => {
    const v = recolteSchema.parse(f);
    create.mutate({ ...v, jour: v.jour || null, notes: v.notes || null }, { onSuccess: onClose });
  };
  return (
    <Dialog open onOpenChange={onClose} title="Nouvelle récolte">
      <form onSubmit={handleSubmit(submit)} className="grid grid-cols-2 gap-3">
        <Field label="Plante" error={formState.errors.plante_id?.message}>
          <Select {...register("plante_id")}>
            <option value="">—</option>
            {(plantes ?? []).map((p) => (
              <option key={p.id} value={p.id}>
                {p.id} ({p.emplacement})
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Masse (g)" error={formState.errors.masse_g?.message}>
          <Input type="number" step="any" min={0} inputMode="decimal" {...register("masse_g")} />
        </Field>
        <Field label="Jour (vide : aujourd’hui)">
          <Input type="date" {...register("jour")} />
        </Field>
        <Field label="Notes" error={formState.errors.notes?.message}>
          <Input {...register("notes")} />
        </Field>
        {create.error && (
          <div className="col-span-2">
            <ErrorBox error={create.error} />
          </div>
        )}
        <Button type="submit" className="col-span-2 justify-self-end" disabled={create.isPending}>
          Enregistrer
        </Button>
      </form>
    </Dialog>
  );
}

export function Recoltes({ data, zone }: { data: Consommation; zone?: string }) {
  const [ajout, setAjout] = useState(false);
  const { data: recoltes, error } = useRecoltes({ zone, du: data.du, au: data.au });
  const supprimer = useDeleteRecolte();
  const { kg, par_kg } = data.recolte;
  return (
    <Card>
      <CardHeader
        title="Récoltes"
        action={
          <Button size="sm" variant="outline" onClick={() => setAjout(true)}>
            <Plus size={14} aria-hidden /> Récolte
          </Button>
        }
      />
      <CardBody className="flex flex-col gap-3">
        {par_kg ? (
          <p className="text-sm">
            <strong>{fmtNum(kg, 2)} kg</strong> sur la période, soit par kg :{" "}
            {fmtNum(par_kg.kwh, 1)} kWh ({fmtNum(par_kg.mj, 1)} MJ), {fmtNum(par_kg.litres, 1)} L
            d’eau, {fmtNum(par_kg.ml, 0)} mL d’intrants
            {par_kg.cout !== null && `, ${fmtNum(par_kg.cout, 2)} €`}.
            <span className="block text-xs text-muted-foreground">
              À lire sur une période qui couvre la culture : la consommation des semaines d’avant
              n’est pas comptée.
            </span>
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">Aucune récolte sur la période.</p>
        )}
        {(error ?? supprimer.error) && <ErrorBox error={error ?? supprimer.error} />}
        {recoltes && recoltes.length > 0 && (
          <Table>
            <thead>
              <tr>
                <Th>Jour</Th>
                <Th>Plante</Th>
                <Th>Emplacement</Th>
                <Th className="text-right">Masse (g)</Th>
                <Th>Notes</Th>
                <Th>
                  <span className="sr-only">Actions</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {recoltes.map((r) => (
                <tr key={r.id}>
                  <Td>{fmtDay(r.jour)}</Td>
                  <Td>{r.plante_id}</Td>
                  <Td>{r.emplacement_id}</Td>
                  <Td className="text-right">{fmtNum(r.masse_g, 0)}</Td>
                  <Td>{r.notes}</Td>
                  <Td className="text-right">
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={`Supprimer la récolte de ${r.plante_id} du ${fmtDay(r.jour)}`}
                      disabled={supprimer.isPending}
                      onClick={() => {
                        if (window.confirm("Supprimer cette récolte ?")) supprimer.mutate(r.id);
                      }}
                    >
                      <Trash2 size={14} aria-hidden />
                    </Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </CardBody>
      {ajout && <NouvelleRecolte zone={zone} onClose={() => setAjout(false)} />}
    </Card>
  );
}
