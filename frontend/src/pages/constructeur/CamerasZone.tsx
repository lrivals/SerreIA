// Cameras of the zone in the builder, each one opening the editor of its regions.
import { Camera as CameraIcon } from "lucide-react";
import type { Camera } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";

export function CamerasZone({
  cameras,
  onRegions,
}: {
  cameras: Camera[] | undefined;
  onRegions: (camera: string) => void;
}) {
  return (
    <Card>
      <CardHeader title="Caméras de la zone" />
      <CardBody className="flex flex-wrap gap-2">
        {cameras?.length === 0 && (
          <span className="text-sm text-muted-foreground">Aucune caméra.</span>
        )}
        {cameras?.map((c) => (
          <Button key={c.id} variant="outline" size="sm" onClick={() => onRegions(c.id)}>
            <CameraIcon className="h-3.5 w-3.5" /> {c.id} · {c.regions.filter((r) => r.bbox).length}
            /{c.regions.length} régions
          </Button>
        ))}
      </CardBody>
    </Card>
  );
}
