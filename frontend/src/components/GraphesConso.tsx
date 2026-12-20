// Consumption charts (Recharts), split from the Consommation page so that recharts is only
// fetched once the page has data to draw (loaded through React.lazy, docs/18 U2).
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Consommation as Conso } from "@/api/types";
import { ACTUATOR_LABELS, actuatorColor, fmtDay, fmtNum, orderedActuatorTypes } from "@/lib/format";

export type Measure = "kwh" | "litres" | "ml";

function perDay(data: Conso, measure: Measure) {
  const types = new Set<string>();
  const rows = data.par_jour.map((d) => {
    const row: Record<string, number | string> = { jour: d.jour };
    for (const a of Object.values(d.actionneurs)) {
      const v = a[measure];
      if (v) {
        row[a.type] = ((row[a.type] as number) ?? 0) + v;
        types.add(a.type);
      }
    }
    return row;
  });
  return { rows, types: orderedActuatorTypes(types) };
}

const axis = { tick: { fontSize: 11, fill: "var(--muted-foreground)" }, stroke: "var(--border)" };
const tooltip = {
  contentStyle: { background: "var(--card)", border: "1px solid var(--border)", fontSize: 12 },
};

export function Empile({ data, measure, unite }: { data: Conso; measure: Measure; unite: string }) {
  const { rows, types } = perDay(data, measure);
  if (types.length === 0)
    return <p className="p-4 text-sm text-muted-foreground">Rien sur la période.</p>;
  return (
    <div className="h-64">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="jour" tickFormatter={fmtDay} {...axis} />
          <YAxis width={48} {...axis} />
          <Tooltip
            {...tooltip}
            cursor={{ fill: "var(--muted)" }}
            labelFormatter={(j) => fmtDay(String(j))}
            formatter={(v, name) => [
              `${fmtNum(Number(v), 2)} ${unite}`,
              ACTUATOR_LABELS[String(name)] ?? name,
            ]}
          />
          <Legend
            formatter={(name) => (
              <span className="text-xs text-foreground">{ACTUATOR_LABELS[name] ?? name}</span>
            )}
          />
          {types.map((t, i) => (
            <Bar
              key={t}
              dataKey={t}
              stackId="s"
              fill={actuatorColor(t)}
              stroke="var(--card)"
              strokeWidth={1}
              maxBarSize={40}
              radius={i === types.length - 1 ? [4, 4, 0, 0] : 0}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function Lumiere({ data, zone }: { data: Conso; zone: string }) {
  const rows = data.lumiere
    .filter((l) => l.zone === zone)
    .map((l) => ({
      jour: l.jour,
      led: l.dli_led,
      naturel: l.dli_naturel ?? 0,
      mesure: l.dli_total !== null,
    }));
  const cible = data.dli_cible[zone];
  const top = Math.max(cible ?? 0, ...rows.map((r) => r.led + r.naturel));
  return (
    <div className="h-56">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="jour" tickFormatter={fmtDay} {...axis} />
          <YAxis width={40} domain={[0, Math.ceil(top * 1.1) || 1]} {...axis} />
          <Tooltip
            {...tooltip}
            cursor={{ fill: "var(--muted)" }}
            labelFormatter={(j) => fmtDay(String(j))}
            formatter={(v, name) => [
              `${fmtNum(Number(v), 1)} mol/m²/j`,
              name === "led" ? "LED" : "naturel",
            ]}
          />
          <Legend
            formatter={(n) => (
              <span className="text-xs text-foreground">
                {n === "led" ? "LED" : "naturel (mesuré − LED)"}
              </span>
            )}
          />
          <Bar
            dataKey="naturel"
            stackId="d"
            fill="var(--series-4)"
            stroke="var(--card)"
            strokeWidth={1}
            maxBarSize={40}
            isAnimationActive={false}
          />
          <Bar
            dataKey="led"
            stackId="d"
            fill="var(--series-7)"
            stroke="var(--card)"
            strokeWidth={1}
            maxBarSize={40}
            radius={[4, 4, 0, 0]}
            isAnimationActive={false}
          />
          {cible ? (
            <ReferenceLine
              y={cible}
              stroke="var(--foreground)"
              strokeDasharray="4 3"
              label={{
                value: `cible ${cible}`,
                fontSize: 11,
                fill: "var(--muted-foreground)",
                position: "insideTopRight",
              }}
            />
          ) : null}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
