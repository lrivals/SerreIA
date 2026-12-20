// Drag and drop of the builder with @dnd-kit (docs/18 U5): mouse or pen (a few pixels of
// movement before the drag starts, a click stays a click), finger (long press, so that a quick
// swipe still scrolls the page) and keyboard (Space or Enter, arrows, Space or Enter), with
// French announcements. The logic lives in lib/glisser.
import {
  DndContext,
  DragOverlay,
  KeyboardSensor,
  PointerSensor,
  TouchSensor,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
} from "@dnd-kit/core";
import { useState, type ReactNode } from "react";
import { especeIcon } from "@/lib/especes";
import {
  ANNONCES,
  collision,
  coordonneesClavier,
  deposer,
  INSTRUCTIONS,
  type Charge,
  type CibleDepot,
} from "@/lib/glisser";

/** Mouse and pen only: touch goes to the TouchSensor and its long press. */
class PointeurSensor extends PointerSensor {
  static activators = PointerSensor.activators.map((a) => ({
    ...a,
    handler: (...args: Parameters<typeof a.handler>) =>
      (args[0].nativeEvent as PointerEvent).pointerType !== "touch" && a.handler(...args),
  }));
}

export function GlisserDeposer({ children }: { children: ReactNode }) {
  const sensors = useSensors(
    useSensor(PointeurSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 250, tolerance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: coordonneesClavier }),
  );
  const [enCours, setEnCours] = useState<Charge | null>(null);

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={collision}
      accessibility={{
        announcements: ANNONCES,
        screenReaderInstructions: { draggable: INSTRUCTIONS },
      }}
      // Mouse and finger: a chip follows the pointer. Keyboard: the element stays in place and
      // the emplacement it would land on is highlighted.
      onDragStart={({ active, activatorEvent }: DragStartEvent) =>
        setEnCours(
          activatorEvent instanceof KeyboardEvent
            ? null
            : ((active.data.current?.charge as Charge | undefined) ?? null),
        )
      }
      onDragCancel={() => setEnCours(null)}
      onDragEnd={({ active, over }: DragEndEvent) => {
        setEnCours(null);
        const charge = active.data.current?.charge as Charge | undefined;
        const cible = over?.data.current?.cible as CibleDepot | undefined;
        if (charge && cible) deposer(charge, cible);
      }}
    >
      {children}
      <DragOverlay dropAnimation={null}>
        {enCours && (
          <span className="inline-flex items-center gap-1 rounded-md border border-primary bg-card px-2.5 py-1 text-sm shadow-lg">
            {especeIcon(enCours.espece)} {enCours.espece}
          </span>
        )}
      </DragOverlay>
    </DndContext>
  );
}

/** Something that can be dragged (`id` unique in the page). */
export function useSource(id: string, charge: Charge, disabled = false) {
  return useDraggable({
    id,
    disabled,
    data: { charge },
    attributes: { roleDescription: "élément à glisser" },
  });
}

/** A free emplacement where a species or a plant may land; `null`: occupied, refuses. */
export function useCible(id: string, cible: CibleDepot | null) {
  const { setNodeRef, isOver, active } = useDroppable({
    id: `cible-${id}`,
    data: { cible },
    disabled: !cible,
  });
  return { setNodeRef, isOver: !!cible && isOver, enAttente: !!cible && !!active };
}
