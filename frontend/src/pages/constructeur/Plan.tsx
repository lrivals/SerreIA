// Plan of the zone in the builder: the grid of emplacements and its legend.
import type { ComponentProps } from "react";
import { PlanSerre } from "@/components/PlanSerre";
import { Card, CardBody } from "@/components/ui/card";

export function Plan(props: ComponentProps<typeof PlanSerre>) {
  return (
    <Card>
      <CardBody>
        <PlanSerre {...props} />
        <div className="mt-3 flex flex-wrap gap-4 text-xs text-muted-foreground">
          <span>
            <span className="text-ok">●</span> sain
          </span>
          <span>
            <span className="text-warn">▲</span> à surveiller
          </span>
          <span>
            <span className="text-bad">✖</span> malade / isolée
          </span>
        </div>
      </CardBody>
    </Card>
  );
}
