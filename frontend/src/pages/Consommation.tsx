// Consumption (docs/12 §2.4, docs/09 §5): energy (kWh, €), water (L), light (DLI vs
// target), inputs (mL) per day, stacked per actuator type. Estimated from the actuator
// states as long as no power meter is declared.
import { lazy, Suspense, useState } from "react";
import { useConsommation } from "@/api/hooks";
import { ErrorBox, Loading, PageTitle } from "@/components/common";
import { Recoltes } from "@/components/Recoltes";
import { Badge } from "@/components/ui/badge";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { Table, Td, Th } from "@/components/ui/table";
import { ZoneTabs } from "@/components/ZoneTabs";
import { actuatorColor, fmtDay, fmtNum } from "@/lib/format";

// recharts is fetched on demand, with the charts (docs/18 U2)
const Empile = lazy(() => import("@/components/GraphesConso").then((m) => ({ default: m.Empile })));
const Lumiere = lazy(() =>
  import("@/components/GraphesConso").then((m) => ({ default: m.Lumiere })),
);

function Stat({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <Card className="p-4">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 text-2xl font-semibold">
        {value}
        {unit && <span className="ml-1 text-sm font-normal text-muted-foreground">{unit}</span>}
      </div>
    </Card>
  );
}

export function Consommation() {
  const [zone, setZone] = useState<string | undefined>();
  const [periode, setPeriode] = useState("semaine");
  const { data, isLoading, error } = useConsommation({ zone, periode });
  const zones = data ? Object.keys(data.dli_cible) : [];

  return (
    <>
      <PageTitle title="Consommation">
        <ZoneTabs all value={zone} onChange={setZone} />
        <Select
          className="w-32"
          value={periode}
          onChange={(e) => setPeriode(e.target.value)}
          aria-label="Période"
        >
          <option value="jour">jour</option>
          <option value="semaine">semaine</option>
          <option value="mois">mois</option>
          <option value="trimestre">trimestre</option>
        </Select>
      </PageTitle>
      {isLoading && <Loading />}
      {error && <ErrorBox error={error} />}
      {data && (
        <div className="flex flex-col gap-4">
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            {data.estime && <Badge tone="warn">estimé</Badge>}
            du {fmtDay(data.du)} au {fmtDay(data.au)}
            {data.jour_en_cours && " (jour en cours inclus)"} · {data.note}
          </p>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Énergie" value={fmtNum(data.totaux.kwh, 2)} unit="kWh" />
            <Stat
              label="Coût"
              value={data.totaux.cout !== null ? fmtNum(data.totaux.cout, 2) : "—"}
              unit={data.totaux.cout !== null ? "€" : undefined}
            />
            <Stat
              label={
                data.totaux.litres_circules > 0
                  ? `Eau apportée (+ ${fmtNum(data.totaux.litres_circules, 0)} L recirculés)`
                  : "Eau apportée"
              }
              value={fmtNum(data.totaux.litres, 1)}
              unit="L"
            />
            <Stat label="Intrants" value={fmtNum(data.totaux.ml, 0)} unit="mL" />
          </div>
          <Suspense fallback={<Loading label="Chargement des graphiques…" />}>
            <div className="grid gap-4 xl:grid-cols-2">
              <Card>
                <CardHeader title="Énergie par jour (kWh)" />
                <CardBody>
                  <Empile data={data} measure="kwh" unite="kWh" />
                </CardBody>
              </Card>
              <Card>
                <CardHeader title="Eau apportée par jour (L)" />
                <CardBody>
                  <Empile data={data} measure="litres" unite="L" />
                </CardBody>
              </Card>
              {zones.map((z) => (
                <Card key={z}>
                  <CardHeader title={`Lumière ${z} : DLI obtenu vs cible`} />
                  <CardBody>
                    <Lumiere data={data} zone={z} />
                  </CardBody>
                </Card>
              ))}
              <Card>
                <CardHeader title="Intrants par jour (mL)" />
                <CardBody>
                  <Empile data={data} measure="ml" unite="mL" />
                </CardBody>
              </Card>
            </div>
          </Suspense>
          <Recoltes data={data} zone={zone} />
          <Card>
            <CardHeader title="Par actionneur" />
            <Table>
              <thead>
                <tr>
                  <Th>Actionneur</Th>
                  <Th>Zone</Th>
                  <Th className="text-right">Heures</Th>
                  <Th className="text-right">kWh</Th>
                  <Th className="text-right">€</Th>
                  <Th className="text-right">L apportés</Th>
                  <Th className="text-right">L recirculés</Th>
                  <Th className="text-right">mL</Th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.actionneurs).map(([id, a]) => (
                  <tr key={id}>
                    <Td>
                      <span
                        className="mr-1.5 inline-block h-2.5 w-2.5 rounded-sm"
                        style={{ background: actuatorColor(a.type) }}
                      />
                      {id}
                    </Td>
                    <Td>{a.zone}</Td>
                    <Td className="text-right">{fmtNum(a.heures_on, 1)}</Td>
                    <Td className="text-right">{fmtNum(a.kwh, 3)}</Td>
                    <Td className="text-right">{fmtNum(a.cout, 2)}</Td>
                    <Td className="text-right">{fmtNum(a.litres, 1)}</Td>
                    <Td className="text-right">{fmtNum(a.litres_circules, 0)}</Td>
                    <Td className="text-right">{fmtNum(a.ml, 0)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </Card>
        </div>
      )}
    </>
  );
}
