// Drag and drop logic of the builder (docs/18 U5), independent of React: what is carried,
// where it may land, what is announced to screen readers, and how the arrow keys move from
// one free emplacement to the next.
import {
  rectIntersection,
  pointerWithin,
  type Announcements,
  type CollisionDetection,
  type KeyboardCoordinateGetter,
} from "@dnd-kit/core";

/** What is dragged: a species of the palette, or the plant of an emplacement. */
export type Charge =
  | { type: "espece"; espece: string }
  | { type: "plante"; plante: string; espece: string; emplacement: string };

/** A free emplacement, with the actions of the plan. */
export interface CibleDepot {
  emplacement: string;
  code: string;
  onDropEspece: (emplacement: string, espece: string) => void;
  onMovePlante: (plante: string, emplacement: string) => void;
}

/** Drops `charge` on `cible`: a species opens the planting dialog, a plant is moved. False when
 * nothing happens (a plant dropped back on its own emplacement). */
export function deposer(charge: Charge, cible: CibleDepot): boolean {
  if (charge.type === "espece") {
    cible.onDropEspece(cible.emplacement, charge.espece);
    return true;
  }
  if (charge.emplacement === cible.emplacement) return false;
  cible.onMovePlante(charge.plante, cible.emplacement);
  return true;
}

export const libelle = (c: Charge) =>
  c.type === "espece" ? `l'espèce ${c.espece}` : `la plante ${c.espece} de ${c.emplacement}`;

const charge = (data: Record<string, unknown> | undefined) => data?.charge as Charge | undefined;
const cible = (data: Record<string, unknown> | undefined) => data?.cible as CibleDepot | undefined;
const nom = (data: Record<string, unknown> | undefined) => {
  const c = charge(data);
  return c ? libelle(c) : "l'élément";
};

export const INSTRUCTIONS =
  "Espace ou Entrée pour prendre l'élément, flèches pour aller d'un emplacement libre à " +
  "l'autre, Espace ou Entrée pour le déposer, Échap pour annuler.";

/** What the live region says during a drag (in French, dnd-kit's defaults are in English). */
export const ANNONCES: Announcements = {
  onDragStart: ({ active }) => `Prise de ${nom(active.data.current)}.`,
  onDragOver: ({ active, over }) => {
    const c = cible(over?.data.current);
    return c
      ? `${nom(active.data.current)} au-dessus de l'emplacement libre ${c.code}.`
      : `${nom(active.data.current)} hors d'un emplacement libre.`;
  },
  onDragEnd: ({ active, over }) => {
    const c = cible(over?.data.current);
    return c
      ? `${nom(active.data.current)} déposée sur ${c.code}.`
      : `${nom(active.data.current)} relâchée hors d'un emplacement libre, rien ne change.`;
  },
  onDragCancel: ({ active }) => `Déplacement de ${nom(active.data.current)} annulé.`,
};

/** Pointer or finger: the free emplacement under it. Keyboard (no pointer): the emplacement the
 * dragged element covers the most, none before the first arrow key. */
export const collision: CollisionDetection = (args) =>
  args.pointerCoordinates ? pointerWithin(args) : rectIntersection(args);

const DIRECTIONS: Record<string, [number, number]> = {
  ArrowRight: [1, 0],
  ArrowLeft: [-1, 0],
  ArrowDown: [0, 1],
  ArrowUp: [0, -1],
};

/** Arrow keys: jump to the centre of the nearest free emplacement in that direction (any
 * direction while still outside the plan, e.g. from the palette). */
export const coordonneesClavier: KeyboardCoordinateGetter = (
  event,
  { context: { collisionRect, droppableRects, droppableContainers, over } },
) => {
  const dir = DIRECTIONS[event.code];
  if (!dir || !collisionRect) return undefined;
  event.preventDefault();
  const cx = collisionRect.left + collisionRect.width / 2;
  const cy = collisionRect.top + collisionRect.height / 2;
  type Point = { x: number; y: number; score: number };
  let devant: Point | null = null; // nearest in the direction
  let proche: Point | null = null; // nearest at all
  for (const container of droppableContainers.getEnabled()) {
    const r = droppableRects.get(container.id);
    if (!r) continue;
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const along = (x - cx) * dir[0] + (y - cy) * dir[1];
    const across = Math.abs((x - cx) * dir[1] - (y - cy) * dir[0]);
    const distance = Math.hypot(x - cx, y - cy);
    if (along > 1 && along + 2 * across < (devant?.score ?? Infinity))
      devant = { x, y, score: along + 2 * across };
    if (distance < (proche?.score ?? Infinity)) proche = { x, y, score: distance };
  }
  const best = devant ?? (over ? null : proche);
  return best
    ? { x: best.x - collisionRect.width / 2, y: best.y - collisionRect.height / 2 }
    : undefined;
};
