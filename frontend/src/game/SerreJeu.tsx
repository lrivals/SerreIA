// Game view in pixel art (docs/13): the same greenhouse as the classic UI, built tile by
// tile and brought to life by a gardener who replays the real events. Phaser draws, React
// owns the data (TanStack Query), the overlays and every API call. `/jeu?demo=1`: offline
// demonstration from public/demo/serre-demo.json; `/jeu?demo=journee`: the frozen history
// of a simulated scenario (docs/16, `make scenario-figer NOM=journee`).
// This file assembles the parts: data and live events (useLiveJeu, useDonneesJeu, useRejeu,
// useHorloge), the Phaser scene (PhaserVue, useSceneJeu), the panels and dialogs of ./ui.
import { useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import type { Actionneur, EmplacementPlan } from "@/api/types";
import { ErrorBox, Loading } from "@/components/common";
import type { LiveEvent } from "@/live/LiveProvider";
import { creerBus, type Outil } from "./bus";
import { useDonneesApi, useDonneesDemo, type Source } from "./donnees";
import { construireMonde, type Ref } from "./monde";
import { PhaserVue, type PhaserApi } from "./PhaserVue";
import { FileTaches, type Tache } from "./tasks/fileTaches";
import { BarreEtat } from "./ui/BarreEtat";
import { BarreOutils } from "./ui/BarreOutils";
import { CalquesScene } from "./ui/CalquesScene";
import { DialoguesConstruction } from "./ui/DialoguesConstruction";
import { DialoguesSerre } from "./ui/DialoguesSerre";
import { PanneauLateral } from "./ui/PanneauLateral";
import "./ui/pixel.css";
import { useConstruction } from "./useConstruction";
import { useDonneesJeu } from "./useDonneesJeu";
import { useHorloge } from "./useHorloge";
import { useLiveJeu } from "./useLiveJeu";
import { useRejeu } from "./useRejeu";
import { depotScene, useSceneJeu, type Mode } from "./useSceneJeu";

export default function SerreJeu() {
  const [params] = useSearchParams();
  const demo = params.get("demo");
  return demo ? <JeuDemo nom={demo} /> : <JeuApi />;
}

function JeuApi() {
  const [construction, setConstruction] = useState(false);
  const source = useDonneesApi(construction);
  return <Jeu source={source} setConstruction={setConstruction} />;
}

function JeuDemo({ nom }: { nom: string }) {
  const source = useDonneesDemo(nom);
  return <Jeu source={source} setConstruction={() => undefined} demo={source.evenements} />;
}

function Jeu({
  source,
  setConstruction,
  demo,
}: {
  source: Source;
  setConstruction: (c: boolean) => void;
  demo?: { t: number; evenement: LiveEvent }[];
}) {
  const navigate = useNavigate();
  const bus = useMemo(creerBus, []);
  const file = useMemo(() => new FileTaches(), []);
  const phaser = useRef<PhaserApi>(null);
  const [mode, setModeState] = useState<Mode>("vivant");
  const [outil, setOutil] = useState<Outil>("poser");
  const [selection, setSelection] = useState<Ref | null>(null);
  const [fiche, setFiche] = useState<EmplacementPlan | null>(null);
  const [commande, setCommande] = useState<Actionneur | null>(null);
  const [phone, setPhone] = useState(false);
  const [jardinier, setJardinier] = useState<{ message: string } | null>(null);
  const [conversation, setConversation] = useState<string | null>(null);
  const [tache, setTache] = useState<Tache | null>(null);
  const [zoneInv, setZoneInv] = useState<string | null>(null);
  const [reduire, setReduire] = useState(
    () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false,
  );
  const lectureSeule = source.lectureSeule;

  // --- data: live events, replay, the world drawn by Phaser ---------------------------
  const live = useLiveJeu({
    bus,
    file,
    donnees: source.donnees,
    demo,
    ecoute: !demo && mode !== "rejeu",
  });
  const zones = useMemo(
    () => (source.donnees?.zones ?? []).map((z) => z.id),
    [source.donnees?.zones],
  );
  const rejeu = useRejeu(zones, (evts) => evts.forEach((e) => live.recevoir(e.evenement, e.ts)));
  const donnees = useDonneesJeu(source.donnees, rejeu, live.etatsLive, live.noeudsLive);
  const monde = useMemo(() => (donnees ? construireMonde(donnees) : null), [donnees]);
  const { heure, libelle } = useHorloge(donnees?.serre?.fuseau ?? "Europe/Paris", rejeu.etat);
  const constr = useConstruction(monde, donnees);
  useSceneJeu({
    bus,
    phaser,
    monde,
    heure,
    reduire,
    mode,
    outil,
    version: donnees?.serre?.config_version,
    constr,
    onSelection: setSelection,
    onJardinier: () => setJardinier({ message: "" }),
    onTache: setTache,
  });

  const setMode = (m: Mode) => {
    setModeState(m);
    setConstruction(m === "construction");
    rejeu.setActif(m === "rejeu");
    setSelection(null);
  };

  if (source.chargement) return <Loading label="Chargement de la serre…" />;
  if (source.erreur) return <ErrorBox error={source.erreur} />;
  if (!donnees) return null;

  return (
    <div className="jeu -m-4 flex h-[calc(100vh-3rem)] flex-col md:-m-6">
      <BarreEtat
        donnees={donnees}
        conso={source.conso}
        heure={libelle}
        rejeu={rejeu.etat.actif ? `${libelle} · ×${rejeu.etat.vitesse}` : null}
        tache={tache}
        connecte={live.connecte || !!demo}
        onPropositions={() => navigate("/decisions?statut=proposee")}
        onPhone={() => setPhone(!phone)}
      />
      <div className="flex min-h-0 flex-1">
        {mode === "construction" && (
          <PanneauLateral
            donnees={donnees}
            zone={zoneInv}
            onZone={setZoneInv}
            onGlisser={() => setOutil("poser")}
          />
        )}
        <div
          className="relative min-w-0 flex-1 overflow-hidden"
          {...depotScene(bus, phaser, constr)}
        >
          <PhaserVue
            ref={phaser}
            bus={bus}
            file={file}
            monde={monde}
            reduire={reduire}
            className="absolute inset-0"
          />
          <CalquesScene
            bus={bus}
            donnees={donnees}
            conso={source.conso}
            lectureSeule={lectureSeule}
            construction={mode === "construction"}
            message={constr.message}
            phone={phone}
            setPhone={setPhone}
            reduire={reduire}
            setReduire={setReduire}
            selection={selection}
            setSelection={setSelection}
            setFiche={setFiche}
            setCommande={setCommande}
            setJardinier={setJardinier}
          />
        </div>
      </div>

      <BarreOutils
        mode={mode}
        setMode={setMode}
        lectureSeule={lectureSeule}
        outil={outil}
        setOutil={setOutil}
        constr={constr}
        rejeu={rejeu}
      />

      <DialoguesSerre
        donnees={donnees}
        fiche={fiche}
        setFiche={setFiche}
        commande={commande}
        setCommande={setCommande}
        jardinier={jardinier}
        setJardinier={setJardinier}
        conversation={conversation}
        setConversation={setConversation}
      />
      <DialoguesConstruction constr={constr} donnees={donnees} />
    </div>
  );
}
