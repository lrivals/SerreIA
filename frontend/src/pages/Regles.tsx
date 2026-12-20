// Rules editor (docs/18 U8): regles.yaml and the recipes as YAML text, a draft saved on the
// server, checked (errors refuse the publication, warnings do not), compared with the
// published version, then published as a new version exported with serre.yaml (docs/09 §8).
import { AlertTriangle, CheckCircle2, FileDiff, ShieldCheck, Upload } from "lucide-react";
import { useState } from "react";
import {
  useAbandonnerRegles,
  useDiffRegles,
  useEnregistrerRegles,
  useEtatRegles,
  usePublierRegles,
  useVerifierRegles,
  useVersionsRegles,
  versionRegles,
} from "@/api/hooks";
import type { DiffRegles, DocumentRegles, EtatRegles, VerificationRegles } from "@/api/types";
import { Empty, ErrorBox, Loading, PageTitle } from "@/components/common";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { fmtDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const DOCUMENTS: Record<DocumentRegles, { label: string; aide: string }> = {
  regles: {
    label: "Seuils des règles",
    aide: "regles.yaml : seuils des règles « classification → action » et validation par règle (docs/10 §5).",
  },
  recettes: {
    label: "Recettes",
    aide: "recettes.yaml : consignes par espèce et par stade (docs/09 §6).",
  },
};

const SOURCES: Record<string, string> = {
  fichier: "fichier du dépôt (jamais publié depuis l'éditeur)",
  base: "recettes de la base",
};

export function Regles() {
  const [doc, setDoc] = useState<DocumentRegles>("regles");
  return (
    <div>
      <PageTitle title="Règles et recettes" />
      <Tabs value={doc} onValueChange={(v) => setDoc(v as DocumentRegles)} className="mb-3">
        <TabsList aria-label="Document édité">
          {(Object.keys(DOCUMENTS) as DocumentRegles[]).map((d) => (
            <TabsTrigger key={d} value={d}>
              {DOCUMENTS[d].label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      <Editeur key={doc} doc={doc} />
    </div>
  );
}

function Editeur({ doc }: { doc: DocumentRegles }) {
  const etat = useEtatRegles(doc);
  if (etat.isLoading) return <Loading />;
  if (etat.error || !etat.data) return <ErrorBox error={etat.error} />;
  return <EditeurCharge doc={doc} etat={etat.data} />;
}

type Vue = "verification" | "diff" | "publication" | null;

function EditeurCharge({ doc, etat }: { doc: DocumentRegles; etat: EtatRegles }) {
  // Text typed in the page; null = the draft of the server.
  const [local, setLocal] = useState<string | null>(null);
  const [vue, setVue] = useState<Vue>(null);
  const texte = local ?? etat.brouillon;
  const enregistrer = useEnregistrerRegles(doc);
  const abandonner = useAbandonnerRegles(doc);
  const verifier = useVerifierRegles(doc);
  const diff = useDiffRegles(doc);
  const publier = usePublierRegles(doc);
  const occupe = [enregistrer, abandonner, verifier, diff, publier].some((m) => m.isPending);
  const nonEnregistre = local !== null && local !== etat.brouillon;

  const lancer = (v: Vue, run: () => void) => {
    setVue(v);
    run();
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
      <Card>
        <CardHeader
          title={DOCUMENTS[doc].label}
          action={
            <div className="flex flex-wrap items-center gap-1.5">
              {nonEnregistre && <Badge tone="warn">non enregistré</Badge>}
              {etat.modifie && <Badge tone="info">brouillon</Badge>}
              <span className="text-xs text-muted-foreground">
                publié : {SOURCES[etat.de] ?? etat.de}
              </span>
            </div>
          }
        />
        <CardBody className="flex flex-col gap-3">
          <p className="text-xs text-muted-foreground">{DOCUMENTS[doc].aide}</p>
          {etat.hors_editeur && (
            <p role="status" className="rounded-md border border-warn/50 bg-warn/10 p-2 text-sm">
              <AlertTriangle className="mr-1 inline h-4 w-4 text-warn" />
              Recettes modifiées par le constructeur depuis v{etat.version} : la référence est la
              base.
            </p>
          )}
          <textarea
            aria-label={`Contenu YAML : ${DOCUMENTS[doc].label}`}
            className="min-h-[55vh] w-full resize-y rounded-md border bg-background p-2 font-mono text-xs leading-5"
            spellCheck={false}
            value={texte}
            onChange={(e) => setLocal(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              disabled={occupe}
              onClick={() =>
                lancer(null, () => enregistrer.mutate(texte, { onSuccess: () => setLocal(null) }))
              }
            >
              Enregistrer le brouillon
            </Button>
            <Button
              variant="outline"
              disabled={occupe}
              onClick={() => lancer("verification", () => verifier.mutate(texte))}
            >
              <ShieldCheck className="h-4 w-4" /> Vérifier
            </Button>
            <Button
              variant="outline"
              disabled={occupe}
              onClick={() =>
                lancer("diff", () => diff.mutate(texte, { onSuccess: () => setLocal(null) }))
              }
            >
              <FileDiff className="h-4 w-4" /> Voir le diff
            </Button>
            <Button
              disabled={occupe}
              onClick={() =>
                lancer("publication", () =>
                  publier.mutate(texte, { onSuccess: () => setLocal(null) }),
                )
              }
            >
              <Upload className="h-4 w-4" /> Publier
            </Button>
            <Button
              variant="ghost"
              disabled={occupe || (!etat.modifie && local === null)}
              onClick={() =>
                lancer(null, () =>
                  abandonner.mutate(undefined, { onSuccess: () => setLocal(null) }),
                )
              }
            >
              Abandonner le brouillon
            </Button>
          </div>
          {enregistrer.error && <ErrorBox error={enregistrer.error} />}
          {abandonner.error && <ErrorBox error={abandonner.error} />}
          {vue === "verification" && verifier.error && <ErrorBox error={verifier.error} />}
          {vue === "verification" && verifier.data && <Verification v={verifier.data} />}
          {vue === "diff" && diff.error && <ErrorBox error={diff.error} />}
          {vue === "diff" && diff.data && <Diff d={diff.data} />}
          {vue === "publication" && publier.error && <ErrorBox error={publier.error} />}
          {vue === "publication" && publier.data && (
            <div role="status" className="flex flex-col gap-1 text-sm">
              <p className="flex items-center gap-2 font-medium">
                <CheckCircle2 className="h-4 w-4 text-ok" />
                {DOCUMENTS[doc].label} v{publier.data.version}{" "}
                {publier.data.nouvelle ? "publiée" : "inchangée"}, configuration v
                {publier.data.config_version}
              </p>
              <p className="font-mono text-xs text-muted-foreground">{publier.data.fichier}</p>
              <Liste items={publier.data.avertissements} className="text-warn" />
            </div>
          )}
        </CardBody>
      </Card>
      <Historique doc={doc} onCharger={setLocal} />
    </div>
  );
}

function Liste({ items, className }: { items: string[]; className?: string }) {
  if (items.length === 0) return null;
  return (
    <ul className={cn("ml-5 list-disc space-y-0.5 text-sm", className)}>
      {items.map((w) => (
        <li key={w}>{w}</li>
      ))}
    </ul>
  );
}

function Verification({ v }: { v: VerificationRegles }) {
  return (
    <div
      role="status"
      className={cn(
        "rounded-md border p-3 text-sm",
        v.valide ? "border-ok/50 bg-ok/10" : "border-bad/50 bg-bad/10",
      )}
    >
      <p className="mb-1 font-medium">
        {v.valide
          ? `Document valide${v.avertissements.length ? `, ${v.avertissements.length} avertissement(s)` : ""}`
          : `${v.erreurs.length} erreur(s) : publication impossible`}
      </p>
      <Liste items={v.erreurs} className="text-bad" />
      <Liste items={v.avertissements} />
    </div>
  );
}

function Diff({ d }: { d: DiffRegles }) {
  if (d.identique)
    return <p className="text-sm">Aucune différence avec la version publiée ({d.de}).</p>;
  return (
    <pre
      aria-label={`Différences ${d.de} → ${d.a}`}
      className="max-h-[50vh] overflow-auto rounded-md border bg-muted p-2 text-xs leading-5"
    >
      {d.diff.split("\n").map((line, i) => (
        <div
          key={i}
          className={cn(
            line.startsWith("+") && !line.startsWith("+++") && "bg-ok/15 text-ok",
            line.startsWith("-") && !line.startsWith("---") && "bg-bad/15 text-bad",
            line.startsWith("@@") && "text-info",
          )}
        >
          {line || " "}
        </div>
      ))}
    </pre>
  );
}

function Historique({
  doc,
  onCharger,
}: {
  doc: DocumentRegles;
  onCharger: (texte: string) => void;
}) {
  const versions = useVersionsRegles(doc);
  const [erreur, setErreur] = useState<unknown>(null);
  const charger = (version: number) =>
    versionRegles(doc, version).then((r) => onCharger(r.contenu), setErreur);
  return (
    <Card className="self-start">
      <CardHeader title="Versions publiées" />
      <CardBody>
        {versions.isLoading && <Loading />}
        {versions.error && <ErrorBox error={versions.error} />}
        {erreur !== null && <ErrorBox error={erreur} />}
        {versions.data?.length === 0 && <Empty>Aucune version publiée depuis l'éditeur.</Empty>}
        <ul className="flex flex-col gap-2">
          {versions.data?.map((v) => (
            <li key={v.version} className="flex items-center justify-between gap-2 text-sm">
              <div>
                <span className="font-medium">v{v.version}</span>{" "}
                <span className="text-xs text-muted-foreground">{fmtDateTime(v.ts)}</span>
                {v.config_version !== null && (
                  <div className="text-xs text-muted-foreground">
                    configuration v{v.config_version}
                  </div>
                )}
              </div>
              <Button
                size="sm"
                variant="outline"
                aria-label={`Charger v${v.version} dans l'éditeur`}
                onClick={() => void charger(v.version)}
              >
                Charger
              </Button>
            </li>
          ))}
        </ul>
      </CardBody>
    </Card>
  );
}
