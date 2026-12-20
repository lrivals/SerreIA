// React ↔ Phaser synchronisation of the game view (docs/13 §7): the world, the clock, the
// animations and the builder mode pushed to the scene (again once it is ready), the gardener's
// envelope after a publication, and the gestures coming back from the scene.
import { useEffect, useRef, type DragEvent, type RefObject } from "react";
import type { Disposition } from "@/api/types";
import type { Bus, Outil } from "./bus";
import type { Monde, Ref } from "./monde";
import type { PhaserApi } from "./PhaserVue";
import type { Tache } from "./tasks/fileTaches";
import { DND_JEU, type Article } from "./ui/Inventaire";
import type { useConstruction } from "./useConstruction";

export type Mode = "vivant" | "construction" | "rejeu";

export function useSceneJeu({
  bus,
  phaser,
  monde,
  heure,
  reduire,
  mode,
  outil,
  version,
  constr,
  onSelection,
  onJardinier,
  onTache,
}: {
  bus: Bus;
  phaser: RefObject<PhaserApi | null>;
  monde: Monde | null;
  heure: number;
  reduire: boolean;
  mode: Mode;
  outil: Outil;
  /** Version of the published configuration. */
  version: number | undefined;
  constr: ReturnType<typeof useConstruction>;
  onSelection: (r: Ref) => void;
  onJardinier: () => void;
  onTache: (t: Tache | null) => void;
}) {
  useEffect(() => {
    if (monde) bus.emit("donnees:maj", monde);
  }, [bus, monde]);
  useEffect(() => {
    bus.emit("horloge:heure", { heure });
  }, [bus, heure]);
  useEffect(() => {
    bus.emit("reduire:animations", reduire);
  }, [bus, reduire]);
  useEffect(() => {
    bus.emit("mode:construction", { actif: mode === "construction", outil });
  }, [bus, mode, outil]);

  // end-to-end tests (browser driven by automation only): the world and the screen point of
  // a tile, to drop the inventory on the canvas
  useEffect(() => {
    if (!navigator.webdriver) return;
    const w = window as unknown as { __serreJeu?: unknown };
    w.__serreJeu = {
      monde: () => etatScene.current.monde,
      ecran: (x: number, y: number) => phaser.current?.ecranDeCase(x, y) ?? null,
    };
    return () => void delete w.__serreJeu;
  }, [phaser]);

  // the scene may start after these were sent: send them again once it is ready
  const etatScene = useRef({ heure, reduire, mode, outil, monde });
  etatScene.current = { heure, reduire, mode, outil, monde };
  useEffect(() => {
    const pret = () => {
      const e = etatScene.current;
      if (e.monde) bus.emit("donnees:maj", e.monde);
      bus.emit("horloge:heure", { heure: e.heure });
      bus.emit("reduire:animations", e.reduire);
      bus.emit("mode:construction", { actif: e.mode === "construction", outil: e.outil });
    };
    bus.on("scene:prete", pret);
    return () => bus.off("scene:prete", pret);
  }, [bus]);

  // configuration published: the gardener brings the envelope to the Pi
  const versionPrec = useRef(version);
  useEffect(() => {
    if (versionPrec.current !== undefined && version !== undefined && version > versionPrec.current)
      bus.emit("jardinier:enveloppe");
    versionPrec.current = version;
  }, [bus, version]);

  // --- gestures from Phaser ------------------------------------------------------------
  const etatJeu = useRef({ mode, outil, constr, onSelection, onJardinier, onTache });
  etatJeu.current = { mode, outil, constr, onSelection, onJardinier, onTache };
  useEffect(() => {
    const clic = (r: Ref) => {
      const { mode, outil, constr, onSelection } = etatJeu.current;
      if (mode === "construction" && outil === "gomme") constr.gomme(r);
      else onSelection(r);
    };
    const deplace = ({ ref, x, y }: { ref: Ref; x: number; y: number }) =>
      etatJeu.current.constr.deplace(ref, x, y);
    const zone = (d: Disposition) =>
      etatJeu.current.constr.setDialogue({ kind: "zone", disposition: d });
    const parler = () => etatJeu.current.onJardinier();
    const tache = (t: Tache | null) => etatJeu.current.onTache(t);
    bus.on("objet:clic", clic);
    bus.on("objet:deplace", deplace);
    bus.on("construction:zone", zone);
    bus.on("jardinier:clic", parler);
    bus.on("jardinier:tache", tache);
    return () => {
      bus.off("objet:clic", clic);
      bus.off("objet:deplace", deplace);
      bus.off("construction:zone", zone);
      bus.off("jardinier:clic", parler);
      bus.off("jardinier:tache", tache);
    };
  }, [bus]);
}

/** Drag and drop of the inventory onto the canvas: hovered tile shown by the scene, then the
 * article placed on the tile under the pointer. */
export function depotScene(
  bus: Bus,
  phaser: RefObject<PhaserApi | null>,
  constr: Pick<ReturnType<typeof useConstruction>, "depot">,
) {
  return {
    onDragOver: (e: DragEvent) => {
      if (!e.dataTransfer.types.includes(DND_JEU)) return;
      e.preventDefault();
      bus.emit("construction:survol", { clientX: e.clientX, clientY: e.clientY });
    },
    onDragLeave: () => bus.emit("construction:survol", null),
    onDrop: (e: DragEvent) => {
      const brut = e.dataTransfer.getData(DND_JEU);
      bus.emit("construction:survol", null);
      if (!brut) return;
      e.preventDefault();
      const c = phaser.current?.caseEcran(e.clientX, e.clientY);
      if (c) constr.depot(JSON.parse(brut) as Article, c.x, c.y);
    },
  };
}
