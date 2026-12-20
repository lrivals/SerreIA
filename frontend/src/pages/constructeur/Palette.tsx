// Palette of the builder: the species of the recipes, and any other one typed in, dragged onto
// an empty emplacement of the plan (mouse, long press of the finger or keyboard, docs/18 U5).
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useSource } from "@/components/GlisserDeposer";
import { especeIcon } from "@/lib/especes";
import { cn } from "@/lib/utils";

function Espece({ espece, id, autre = false }: { espece: string; id: string; autre?: boolean }) {
  const { setNodeRef, attributes, listeners, isDragging } = useSource(id, {
    type: "espece",
    espece,
  });
  return (
    <button
      ref={setNodeRef}
      type="button"
      {...attributes}
      {...listeners}
      aria-label={`Espèce ${espece}`}
      className={cn(
        "inline-flex min-h-8 cursor-grab touch-manipulation items-center gap-1 rounded-md border bg-card px-2.5 py-1 text-sm select-none [-webkit-touch-callout:none] hover:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring active:cursor-grabbing pointer-coarse:min-h-11 pointer-coarse:px-3.5",
        autre && "border-dashed",
        isDragging && "opacity-50",
      )}
      data-testid={`palette-${id === "palette-autre" ? "autre" : espece}`}
    >
      <span aria-hidden>{especeIcon(espece)}</span> {espece}
    </button>
  );
}

export function Palette({
  especes,
  autre,
  onAutre,
}: {
  especes: string[];
  autre: string;
  onAutre: (espece: string) => void;
}) {
  return (
    <Card>
      <CardHeader title="Palette" />
      <CardBody className="flex flex-wrap items-center gap-2">
        {especes.map((e) => (
          <Espece key={e} espece={e} id={`palette-${e}`} />
        ))}
        <span className="flex items-center gap-1">
          <Input
            className="h-8 w-36 pointer-coarse:h-11"
            placeholder="autre espèce"
            aria-label="Autre espèce"
            value={autre}
            onChange={(ev) => onAutre(ev.target.value.toLowerCase())}
          />
          {autre && <Espece espece={autre} id="palette-autre" autre />}
        </span>
        <span className="text-xs text-muted-foreground">
          Glisser une espèce sur un emplacement vide ; glisser une plante pour la déplacer. Au doigt
          : appui long puis glisser. Au clavier : Espace pour prendre, flèches, Espace pour déposer.
        </span>
      </CardBody>
    </Card>
  );
}
