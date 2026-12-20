import { RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ignorerMiseAJour, usePwa } from "./etat";

/** "New version" prompt (docs/18 U6): the service worker waits until the user accepts, so a
 * form being filled is never lost to a reload. */
export function MiseAJour() {
  const { mettreAJour } = usePwa();
  if (!mettreAJour) return null;
  return (
    <div
      role="status"
      className="fixed right-3 bottom-3 left-3 z-50 flex flex-wrap items-center gap-2 rounded-md border bg-card p-3 text-sm shadow-lg sm:left-auto sm:max-w-sm"
    >
      <span className="flex-1">Une nouvelle version de SerreIA est disponible.</span>
      <Button size="sm" onClick={mettreAJour}>
        <RefreshCw className="h-3.5 w-3.5" /> Mettre à jour
      </Button>
      <Button size="sm" variant="ghost" onClick={ignorerMiseAJour}>
        Plus tard
      </Button>
    </div>
  );
}
