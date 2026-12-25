// System screen (docs/18 U9): `GET /api/health` (A5) refreshed every 10 s. The server
// (database, broker, simulation), the controller and the ingestion with their counters,
// the budgets of the agent (tokens, euros: docs/18 G3) and the answers to its proposals
// (docs/11 §6), then the nodes with the age of their last message, and the notifications of
// the critical alerts in this browser (docs/18 U6).
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useBilanAgent, useHealth } from "@/api/hooks";
import type { Health } from "@/api/types";
import { ErrorBox, Loading, PageTitle } from "@/components/common";
import { Badge, type Tone } from "@/components/ui/badge";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Table, Td, Th } from "@/components/ui/table";
import { fmtDateTime, fmtDuration, fmtNum } from "@/lib/format";
import { Notifications } from "@/pwa/Notifications";

/** Age of a message: "< 1 s", "12 s", "3 min", "2 h"; "—" when never received. */
export function fmtAge(s?: number | null): string {
  if (s === null || s === undefined) return "—";
  return s < 1 ? "< 1 s" : fmtDuration(s);
}

const BROKER: Record<Health["broker"]["mode"], string> = {
  broker: "broker MQTT",
  simulation: "bus de la simulation",
  interne: "bus interne",
  aucun: "aucun (lecture seule)",
};

function Etat({
  ok,
  oui,
  non,
  tone = "bad",
}: {
  ok: boolean | null | undefined;
  oui: string;
  non: string;
  tone?: Tone;
}) {
  if (ok === null || ok === undefined) return <Badge>inconnu</Badge>;
  return <Badge tone={ok ? "ok" : tone}>{ok ? oui : non}</Badge>;
}

function Ligne({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-right tabular-nums">{children}</dd>
    </div>
  );
}

function Serveur({ h }: { h: Health }) {
  return (
    <Card>
      <CardHeader title="Serveur" />
      <CardBody>
        <dl>
          <Ligne label="Base de données">
            <Etat ok={h.base.ok} oui="joignable" non="injoignable" />
          </Ligne>
          {h.base.erreur && <p className="pb-1 text-xs text-bad">{h.base.erreur}</p>}
          <Ligne label="MQTT">
            {BROKER[h.broker.mode]}{" "}
            {h.broker.connecte !== null && h.broker.connecte !== undefined && (
              <Etat ok={h.broker.connecte} oui="connecté" non="déconnecté" />
            )}
          </Ligne>
          {h.simulation && (
            <>
              <Ligne label="Simulation">
                <Etat ok={h.simulation.en_marche} oui="en marche" non="arrêtée" />
              </Ligne>
              <Ligne label="Heure simulée">
                {fmtDateTime(h.simulation.t)} (× {fmtNum(h.simulation.accel)})
              </Ligne>
              {h.simulation.erreur && (
                <p className="pb-1 text-xs text-bad">{h.simulation.erreur}</p>
              )}
            </>
          )}
          <Ligne label="Heure du serveur">{fmtDateTime(h.maintenant)}</Ligne>
        </dl>
      </CardBody>
    </Card>
  );
}

function Controleur({ c }: { c: Health["controleur"] }) {
  return (
    <Card>
      <CardHeader
        title="Contrôleur"
        action={
          c && <Etat ok={c.status ? c.status === "online" : null} oui="en ligne" non="hors ligne" />
        }
      />
      <CardBody>
        {!c ? (
          <p className="text-sm text-muted-foreground">
            Aucune nouvelle du contrôleur (ni status ni compteurs).
          </p>
        ) : (
          <dl>
            <Ligne label="Derniers compteurs">il y a {fmtAge(c.age_s)}</Ligne>
            <Ligne label="Cycles">{fmtNum(c.ticks, 0)}</Ligne>
            <Ligne label="Cycles en erreur">
              <span className={c.erreurs ? "text-bad" : undefined}>{fmtNum(c.erreurs, 0)}</span>
            </Ligne>
            <Ligne label="Durée du dernier cycle">
              {c.duree_tick_s === null || c.duree_tick_s === undefined
                ? "—"
                : `${fmtNum(c.duree_tick_s * 1000, 0)} ms`}
            </Ligne>
            <Ligne label="Depuis">{fmtDateTime(c.depuis)}</Ligne>
          </dl>
        )}
      </CardBody>
    </Card>
  );
}

function Ingestion({ i }: { i: Health["ingestion"] }) {
  return (
    <Card>
      <CardHeader
        title="Ingestion"
        action={i && <Badge>{i.source === "processus" ? "même processus" : "par MQTT"}</Badge>}
      />
      <CardBody>
        {!i ? (
          <p className="text-sm text-muted-foreground">
            Compteurs indisponibles : l'ingestion n'a rien publié.
          </p>
        ) : (
          <dl>
            {i.source === "mqtt" && (
              <Ligne label="Derniers compteurs">il y a {fmtAge(i.age_s)}</Ligne>
            )}
            <Ligne label="En file">{fmtNum(i.file, 0)}</Ligne>
            <Ligne label="Perdus">
              <span className={i.perdus ? "font-medium text-bad" : undefined}>
                {fmtNum(i.perdus, 0)}
              </span>
            </Ligne>
            <Ligne label="Reçus">{fmtNum(i.recus, 0)}</Ligne>
            <Ligne label="Rejetés">{fmtNum(i.rejets, 0)}</Ligne>
            <Ligne label="Écrits">{fmtNum(i.ecrits, 0)}</Ligne>
          </dl>
        )}
      </CardBody>
    </Card>
  );
}

/** Share of a daily budget spent, or null without a budget or a count. */
export function part(spent?: number | null, budget?: number | null): number | null {
  return spent !== null && spent !== undefined && budget ? spent / budget : null;
}

/** Euros: "0,42 €", "—" when unknown. */
export function fmtEur(v?: number | null): string {
  if (v === null || v === undefined) return "—";
  return `${v.toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`;
}

function Jauge({ part, label }: { part: number | null; label: string }) {
  if (part === null) return null;
  return (
    <div
      className="mt-2 h-2 overflow-hidden rounded-full bg-muted"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(part * 100)}
    >
      <div
        className={part >= 0.9 ? "h-full bg-bad" : "h-full bg-primary"}
        style={{ width: `${Math.min(100, part * 100)}%` }}
      />
    </div>
  );
}

const OUTILS: Record<string, string> = {
  proposer_action: "Actions",
  proposer_consigne: "Consignes",
  proposer_etat_plante: "États de plante",
};

/** What the user answered to the proposals of the agent (docs/11 §6). */
function Propositions() {
  const { data: b, error } = useBilanAgent();
  if (error) return <ErrorBox error={error} />;
  if (!b) return null;
  if (b.total === 0)
    return (
      <p className="text-sm text-muted-foreground">Aucune proposition depuis {b.jours} jours.</p>
    );
  const pct = (taux: number | null) => (taux === null ? "—" : `${fmtNum(taux * 100, 0)} %`);
  return (
    <>
      <dl>
        <Ligne label={`Propositions validées sur ${b.jours} j`}>
          <strong>{pct(b.taux)}</strong> ({b.validees} sur {b.validees + b.rejetees})
        </Ligne>
        {b.par_outil.length > 1 &&
          b.par_outil.map((o) => (
            <Ligne key={o.outil} label={OUTILS[o.outil] ?? o.outil}>
              {pct(o.taux)} ({o.validees} sur {o.validees + o.rejetees})
            </Ligne>
          ))}
        {b.bloquees > 0 && <Ligne label="Validées puis bloquées (sécurité)">{b.bloquees}</Ligne>}
        <Ligne label="Expirées sans réponse">{b.expirees}</Ligne>
        {b.en_attente > 0 && <Ligne label="En attente">{b.en_attente}</Ligne>}
      </dl>
      <Link
        to={`/decisions?${new URLSearchParams({ niveau: "agent", periode: "30 j" })}`}
        className="text-xs text-primary hover:underline"
      >
        Voir ces propositions et les motifs de rejet
      </Link>
    </>
  );
}

function Agent({ a, base }: { a: Health["agent"]; base: boolean }) {
  return (
    <Card>
      <CardHeader
        title="Agent"
        action={<Etat ok={a.disponible} oui="disponible" non="indisponible" tone="neutral" />}
      />
      <CardBody>
        <dl>
          {a.modele && <Ligne label="Modèle">{a.modele}</Ligne>}
          <Ligne label="Tokens sur 24 h">{fmtNum(a.tokens_24h, 0)}</Ligne>
          {a.budget_jour && <Ligne label="Budget journalier">{fmtNum(a.budget_jour, 0)}</Ligne>}
        </dl>
        <Jauge part={part(a.tokens_24h, a.budget_jour)} label="Budget journalier consommé" />
        <dl className="mt-3">
          <Ligne label="Coût sur 24 h">{fmtEur(a.cout_24h_eur)}</Ligne>
          {a.budget_jour_eur && (
            <Ligne label="Budget journalier en euros">{fmtEur(a.budget_jour_eur)}</Ligne>
          )}
        </dl>
        <Jauge part={part(a.cout_24h_eur, a.budget_jour_eur)} label="Budget en euros consommé" />
        {!!a.tokens_sans_prix && (
          <p className="mt-2 text-xs text-muted-foreground">
            {fmtNum(a.tokens_sans_prix, 0)} tokens d'un modèle sans tarif connu, hors coût.
          </p>
        )}
        {base && (
          <div className="mt-3 border-t pt-2">
            <Propositions />
          </div>
        )}
      </CardBody>
    </Card>
  );
}

function Noeuds({ noeuds }: { noeuds: Health["noeuds"] }) {
  return (
    <Card>
      <CardHeader title="Nœuds" />
      {noeuds.length === 0 ? (
        <p className="p-4 text-sm text-muted-foreground">Aucun nœud connu.</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Nœud</Th>
              <Th>État</Th>
              <Th>Dernier message</Th>
              <Th>Il y a</Th>
              <Th>Zones</Th>
            </tr>
          </thead>
          <tbody>
            {noeuds.map((n) => (
              <tr key={n.id}>
                <Td className="font-mono text-xs">{n.id}</Td>
                <Td>
                  <Badge
                    tone={n.status === "online" ? "ok" : n.status === "offline" ? "bad" : "neutral"}
                  >
                    {n.status === "online"
                      ? "en ligne"
                      : n.status === "offline"
                        ? "hors ligne"
                        : "inconnu"}
                  </Badge>
                </Td>
                <Td>{fmtDateTime(n.dernier_message)}</Td>
                <Td className="tabular-nums">{fmtAge(n.age_s)}</Td>
                <Td>{n.zones.join(", ")}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

export function Systeme() {
  const { data: h, isPending, error } = useHealth();
  if (isPending) return <Loading />;
  if (error || !h) return <ErrorBox error={error} />;
  return (
    <div className="flex flex-col gap-4">
      <PageTitle title="Système">
        <Etat
          ok={h.ok}
          oui="tout va bien"
          non={`${h.problemes.length} problème${h.problemes.length > 1 ? "s" : ""}`}
        />
      </PageTitle>
      {h.problemes.length > 0 && (
        <div
          role="alert"
          className="rounded-md border border-bad/40 bg-bad/10 p-3 text-sm text-bad"
        >
          <ul className="list-inside list-disc">
            {h.problemes.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <Serveur h={h} />
        <Controleur c={h.controleur} />
        <Ingestion i={h.ingestion} />
        <Agent a={h.agent} base={h.base.ok} />
      </div>
      <Noeuds noeuds={h.noeuds} />
      <Notifications />
    </div>
  );
}
