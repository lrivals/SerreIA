// Setting "Notifications des alertes critiques" of the System page (docs/18 U6, docs/12 §1):
// state in this browser, turn on / off, test notification.
import { useEffect, useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { activer, desactiver, essai, lireEtat } from "./abonnement";
import { LIBELLE_ETAT, type EtatNotifications } from "./notifications";

const TON: Record<EtatNotifications, Tone> = {
  "non-pris-en-charge": "neutral",
  refusee: "bad",
  active: "ok",
  desactivee: "neutral",
};

const AIDE: Record<EtatNotifications, string> = {
  "non-pris-en-charge":
    "Ce navigateur ne peut pas recevoir de notification ici : il faut l'application servie en HTTPS (ou sur localhost) avec son service worker ; sur iPhone, l'application installée sur l'écran d'accueil.",
  refusee:
    "Les notifications de ce site sont bloquées : les autoriser dans les réglages du navigateur, puis revenir ici.",
  active: "Ce navigateur reçoit une notification pour chaque nouvelle alerte critique.",
  desactivee: "Recevoir sur cet appareil une notification pour chaque nouvelle alerte critique.",
};

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function Notifications() {
  const [etat, setEtat] = useState<EtatNotifications | null>(null);
  const [occupe, setOccupe] = useState(false);
  const [retour, setRetour] = useState<{ ok: boolean; texte: string } | null>(null);

  useEffect(() => {
    let actif = true;
    lireEtat()
      .then((e) => actif && setEtat(e))
      .catch(() => actif && setEtat("non-pris-en-charge"));
    return () => {
      actif = false;
    };
  }, []);

  async function agir(action: () => Promise<void>) {
    setOccupe(true);
    setRetour(null);
    try {
      await action();
    } catch (e) {
      setRetour({ ok: false, texte: message(e) });
    } finally {
      setOccupe(false);
    }
  }

  const basculer = () =>
    agir(async () => {
      const e = etat === "active" ? await desactiver() : await activer();
      setEtat(e);
      if (e === "refusee") setRetour({ ok: false, texte: "Permission refusée." });
    });

  const tester = () =>
    agir(async () => {
      const r = await essai();
      if (r.ok) setRetour({ ok: true, texte: "Notification d'essai envoyée." });
      else if (r.supprime) {
        setEtat(await lireEtat());
        setRetour({ ok: false, texte: "Abonnement expiré : réactiver les notifications." });
      } else setRetour({ ok: false, texte: `Envoi refusé : ${r.erreur ?? "erreur inconnue"}` });
    });

  return (
    <Card>
      <CardHeader
        title="Notifications des alertes critiques"
        action={etat && <Badge tone={TON[etat]}>{LIBELLE_ETAT[etat]}</Badge>}
      />
      <CardBody className="flex flex-col gap-3 text-sm">
        {etat && <p className="text-muted-foreground">{AIDE[etat]}</p>}
        {(etat === "active" || etat === "desactivee") && (
          <div className="flex flex-wrap gap-2">
            <Button
              variant={etat === "active" ? "outline" : "default"}
              disabled={occupe}
              onClick={basculer}
            >
              {etat === "active" ? "Désactiver" : "Activer"}
            </Button>
            {etat === "active" && (
              <Button variant="outline" disabled={occupe} onClick={tester}>
                Envoyer une notification d'essai
              </Button>
            )}
          </div>
        )}
        <p role="status" className={retour?.ok === false ? "text-bad" : undefined}>
          {retour?.texte}
        </p>
      </CardBody>
    </Card>
  );
}
