// Shapes of the API (docs/12 §3), all from the generated schema (`schema.d.ts`, `make openapi`):
// the routes have Pydantic response models (docs/18 A1, `backend/api/reponses/`). Only aliases
// here, under the names the front already used; no hand-written response shape.
import type { components } from "./schema";

export type Schemas = components["schemas"];
export type Range = [number, number];

/** Placement in the game view (docs/13 §3), in tiles; purely visual. */
export type Disposition = Schemas["Disposition"];

// Structure (backend/api/reponses/structure.py)
export type Serre = Schemas["Serre"];
export type Cuve = Schemas["Cuve"];
export type Zone = Schemas["Zone"];
export type ZoneListe = Schemas["ZoneListe"];
export type Contenant = Schemas["Contenant"];
export type Emplacement = Schemas["Emplacement"];
export type EmplacementPlan = Schemas["EmplacementPlan"];
export type ZonePlan = Schemas["ZonePlan"];
export type Recette = Schemas["Recette"];
export type Plante = Schemas["Plante"];
export type PlantePlacee = Schemas["PlantePlacee"];
export type Historique = Schemas["Historique"];
/** Classification of an emplacement; `VisionDetail` (`GET /api/vision`) adds zone, model… */
export type VisionRow = Schemas["VisionResume"];
export type VisionDetail = Schemas["VisionDetail"];

// Equipment (equipements.py)
export type Capteur = Schemas["Capteur"];
export type EtatActionneur = Schemas["EtatActionneur"];
export type Actionneur = Schemas["Actionneur"];
export type Camera = Schemas["Camera"];
export type Noeud = Schemas["Noeud"];

/** `GET /api/health` (docs/18 A5): the server, the nodes, the controller, the ingestion. */
export type Health = Schemas["Health"];
export type NoeudSante = Schemas["NoeudSante"];

// Measurements and dashboard (mesures.py)
export type Serie = Schemas["Serie"];
export type Mesures = Schemas["Mesures"];
export type Tuile = Schemas["Tuile"];
export type Tableau = Schemas["Tableau"];
export type Alerte = Schemas["Alerte"];

// Decisions and actions (decisions.py)
export type DecisionSummary = Schemas["DecisionResume"];
/** The stored evidence is complete (dumped from the contract models): no key missing. */
export type DecisionRecord = Omit<Schemas["DecisionFiche"], "preuves"> & {
  preuves: {
    vision: PreuveVision[];
    capteurs: PreuveCapteur[];
    prevision: Schemas["PreuvePrevision"][];
    consignes: Record<string, unknown>;
  };
};
/** Stored evidence is dumped from the contract models: every key is there. */
export type PreuveCapteur = Required<Schemas["PreuveCapteur"]>;
export type PreuveVision = Required<Schemas["PreuveVision"]>;
export type ActionDetail = Schemas["ActionDetail"];
/** A node of the action tree; its keys depend on its `type`. */
export type TreeNode = Schemas["NoeudArbre"];

// Consumption (consommation.py)
export type ConsoActionneur = Schemas["ConsoActionneur"];
export type Consommation = Schemas["Consommation"];
export type Recolte = Schemas["Recolte"];
export type Humectation = Schemas["Humectation"];
export type CalibrationHumectation = Schemas["Calibration"];
export type EtalonnageSol = Schemas["EtalonnageSol"];

// Configuration (config.py)
export type Coherence = Schemas["Coherence"];
export type ConfigDiff = Schemas["DiffConfig"];
export type Publication = Schemas["Publication"];

// Rules editor (regles.py, docs/18 U8)
export type DocumentRegles = Schemas["EtatRegles"]["document"];
export type EtatRegles = Schemas["EtatRegles"];
export type VerificationRegles = Schemas["VerificationRegles"];
export type DiffRegles = Schemas["DiffRegles"];
export type VersionRegles = Schemas["VersionRegles"];
export type ContenuVersionRegles = Schemas["ContenuVersionRegles"];
export type PublicationRegles = Schemas["PublicationRegles"];

// Agent (agent.py)
export type Conversation = Schemas["ConversationResume"];
export type BilanPropositions = Schemas["BilanPropositions"];
export type ConversationDetail = Schemas["ConversationDetail"];

/** A content block of the Claude API, as stored in a conversation (`MessageAgent.content`,
 * free-form in the schema): the kinds the chat shows. */
export type ContentBlock =
  | { type: "text"; text: string }
  | { type: "tool_use"; id: string; name: string; input: unknown }
  | { type: "tool_result"; tool_use_id: string; content: string; is_error?: boolean }
  | { type: "thinking"; thinking: string }
  | { type: string; [k: string]: unknown };

// Web Push notifications of the critical alerts (push.py, docs/18 U6)
export type ClePush = Schemas["ClePush"];
export type AbonnementPush = Schemas["AbonnementPush"];
export type EssaiPush = Schemas["EssaiPush"];
