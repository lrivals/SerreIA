// Greenhouse builder (docs/12 §2.1): zones, emplacements on a grid, plants dropped from the
// palette, record of an emplacement, camera regions, consistency, publication. The parts live
// in ./constructeur: state (useConstructeur), plan, palette, cameras, inspector and dialogs.
import { Gamepad2, Plus } from "lucide-react";
import { Link } from "react-router-dom";
import { BandeauCoherence, BoutonPublier } from "@/components/ConfigPublication";
import { ErrorBox, Loading, PageTitle } from "@/components/common";
import { EditeurRegions } from "@/components/EditeurRegions";
import { GlisserDeposer } from "@/components/GlisserDeposer";
import { Button } from "@/components/ui/button";
import { ZoneTabs } from "@/components/ZoneTabs";
import { CamerasZone } from "./constructeur/CamerasZone";
import { NouvelEmplacement, NouvellePlante, NouvelleZone } from "./constructeur/Dialogues";
import { Inspecteur } from "./constructeur/Inspecteur";
import { Palette } from "./constructeur/Palette";
import { Plan } from "./constructeur/Plan";
import { useConstructeur } from "./constructeur/useConstructeur";

export function Constructeur() {
  const c = useConstructeur();
  const { zone, plan, cameras, pending, setPending, select } = c;

  return (
    <>
      <PageTitle title={`Constructeur${plan ? ` · ${plan.zone.nom || plan.zone.id}` : ""}`}>
        <Link to="/jeu">
          <Button variant="outline">
            <Gamepad2 className="h-4 w-4" /> Construire en jeu
          </Button>
        </Link>
        <BoutonPublier />
      </PageTitle>
      <BandeauCoherence />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <ZoneTabs value={zone} onChange={c.choisirZone} />
        <Button variant="outline" size="sm" onClick={() => setPending({ kind: "zone" })}>
          <Plus className="h-3.5 w-3.5" /> Zone
        </Button>
      </div>
      {c.isLoading && <Loading />}
      {c.error && <ErrorBox error={c.error} />}
      {c.deplacer.error && <ErrorBox error={c.deplacer.error} />}
      {plan && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
          <div className="flex min-w-0 flex-col gap-4">
            <GlisserDeposer>
              <Plan
                emplacements={plan.emplacements}
                selected={c.selected}
                onSelect={select}
                onDropEspece={(emplacement, espece) =>
                  setPending({ kind: "plante", emplacement, espece })
                }
                onMovePlante={(plante, emplacement) =>
                  c.deplacer.mutate({ id: plante, emplacement })
                }
                onCreateAt={(code, rangee, colonne) =>
                  setPending({ kind: "emplacement", code, rangee, colonne })
                }
              />
              <Palette especes={c.especes} autre={c.autre} onAutre={c.setAutre} />
            </GlisserDeposer>
            <CamerasZone
              cameras={cameras}
              onRegions={(camera) => setPending({ kind: "regions", camera })}
            />
          </div>
          <Inspecteur emplacement={c.current} onClose={() => select(null)} />
        </div>
      )}

      {pending?.kind === "plante" && (
        <NouvellePlante
          {...pending}
          onClose={() => setPending(null)}
          onCreated={() => select(pending.emplacement)}
        />
      )}
      {pending?.kind === "emplacement" && zone && (
        <NouvelEmplacement {...pending} zone={zone} onClose={() => setPending(null)} />
      )}
      {pending?.kind === "zone" && (
        <NouvelleZone
          onClose={() => setPending(null)}
          onCreated={(id) => {
            setPending(null);
            c.choisirZone(id);
          }}
        />
      )}
      {pending?.kind === "regions" && plan && cameras && (
        <EditeurRegions
          open
          onOpenChange={() => setPending(null)}
          camera={cameras.find((cam) => cam.id === pending.camera)!}
          emplacements={plan.emplacements}
        />
      )}
    </>
  );
}
