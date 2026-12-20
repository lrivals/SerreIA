// Dialogs of the live greenhouse in the game view: record of an emplacement, manual command of
// an actuator, and the conversation with the gardener (the agent, docs/13 §6).
import type { Actionneur, EmplacementPlan } from "@/api/types";
import { ChatAgent } from "@/components/ChatAgent";
import { CommandeManuelle } from "@/components/CommandeManuelle";
import { FicheEmplacement } from "@/components/FicheEmplacement";
import { Dialog } from "@/components/ui/dialog";
import { portraitJardinier } from "../mapping";
import type { Donnees } from "../monde";
import { SpriteIcone } from "./SpriteIcone";

export function DialoguesSerre({
  donnees,
  fiche,
  setFiche,
  commande,
  setCommande,
  jardinier,
  setJardinier,
  conversation,
  setConversation,
}: {
  donnees: Pick<Donnees, "plans">;
  fiche: EmplacementPlan | null;
  setFiche: (e: EmplacementPlan | null) => void;
  commande: Actionneur | null;
  setCommande: (a: Actionneur | null) => void;
  /** Conversation with the gardener, opened with a first message ("" : none). */
  jardinier: { message: string } | null;
  setJardinier: (j: { message: string } | null) => void;
  conversation: string | null;
  setConversation: (id: string | null) => void;
}) {
  return (
    <>
      {fiche && (
        <Dialog
          open
          onOpenChange={() => setFiche(null)}
          title={`Fiche ${fiche.id}`}
          className="w-[min(640px,calc(100vw-32px))]"
        >
          <FicheEmplacement
            e={donnees.plans.flatMap((p) => p.emplacements).find((e) => e.id === fiche.id) ?? fiche}
            onClose={() => setFiche(null)}
          />
        </Dialog>
      )}
      {commande && <CommandeManuelle actionneur={commande} onClose={() => setCommande(null)} />}
      {jardinier && (
        <Dialog
          open
          onOpenChange={() => setJardinier(null)}
          title={
            <span className="flex items-center gap-2">
              <SpriteIcone frame={portraitJardinier()} label="le jardinier" /> Le jardinier
            </span>
          }
          description="Il incarne l'agent : mêmes outils, mêmes garde-fous, il ne fait que proposer."
          className="w-[min(760px,calc(100vw-32px))]"
        >
          <ChatAgent
            key={jardinier.message}
            className="h-[60vh]"
            conversationId={conversation}
            onConversation={setConversation}
            messageInitial={jardinier.message}
          />
        </Dialog>
      )}
    </>
  );
}
