// Palette of the builder: the species of the recipes, and any other one typed in, dragged onto
// an empty emplacement of the plan.
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { DND_ESPECE } from "@/components/PlanSerre";
import { especeIcon } from "@/lib/especes";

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
          <span
            key={e}
            draggable
            onDragStart={(ev) => ev.dataTransfer.setData(DND_ESPECE, e)}
            className="cursor-grab rounded-md border bg-card px-2.5 py-1 text-sm select-none hover:border-primary active:cursor-grabbing"
            data-testid={`palette-${e}`}
          >
            {especeIcon(e)} {e}
          </span>
        ))}
        <span className="flex items-center gap-1">
          <Input
            className="h-8 w-36"
            placeholder="autre espèce"
            value={autre}
            onChange={(ev) => onAutre(ev.target.value.toLowerCase())}
          />
          {autre && (
            <span
              draggable
              onDragStart={(ev) => ev.dataTransfer.setData(DND_ESPECE, autre)}
              className="cursor-grab rounded-md border border-dashed px-2.5 py-1 text-sm"
            >
              {especeIcon(autre)} {autre}
            </span>
          )}
        </span>
        <span className="text-xs text-muted-foreground">
          Glisser une espèce sur un emplacement vide ; glisser une plante pour la déplacer.
        </span>
      </CardBody>
    </Card>
  );
}
