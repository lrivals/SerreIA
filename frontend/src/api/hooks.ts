// TanStack Query hooks, one per resource (docs/12 §3). Query keys start with the resource
// name so that the live relay (live/LiveProvider) can invalidate them by kind.
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import { api } from "./client";
import type {
  Actionneur,
  Alerte,
  CalibrationHumectation,
  Camera,
  BilanPropositions,
  Capteur,
  Coherence,
  ConfigDiff,
  Consommation,
  Contenant,
  Conversation,
  Cuve,
  ConversationDetail,
  DecisionRecord,
  DecisionSummary,
  DiffRegles,
  DocumentRegles,
  Emplacement,
  EtatRegles,
  ContenuVersionRegles,
  PublicationRegles,
  VerificationRegles,
  VersionRegles,
  Health,
  Historique,
  EtalonnageSol,
  Humectation,
  Mesures,
  Noeud,
  Plante,
  Publication,
  Recette,
  Recolte,
  Schemas,
  Serre,
  Tableau,
  TreeNode,
  VisionDetail,
  Zone,
  ZonePlan,
} from "./types";

type Params = Record<string, unknown>;

export const useSerres = () =>
  useQuery({ queryKey: ["serres"], queryFn: () => api<Serre[]>("/serres") });
export const useZones = () =>
  useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/zones") });
export const useRecettes = () =>
  useQuery({ queryKey: ["recettes"], queryFn: () => api<Recette[]>("/recettes") });
export const useCuves = () =>
  useQuery({ queryKey: ["cuves"], queryFn: () => api<Cuve[]>("/cuves") });
export const useContenants = () =>
  useQuery({ queryKey: ["contenants"], queryFn: () => api<Contenant[]>("/contenants") });

export const usePlan = (zone?: string) =>
  useQuery({
    queryKey: ["plan", zone],
    queryFn: () => api<ZonePlan>(`/zones/${zone}/plan`),
    enabled: !!zone,
  });

export const usePlantes = (params: Params = {}) =>
  useQuery({ queryKey: ["plantes", params], queryFn: () => api<Plante[]>("/plantes", { params }) });

export const useHistorique = (plante?: string) =>
  useQuery({
    queryKey: ["plantes", "historique", plante],
    queryFn: () => api<Historique>(`/plantes/${plante}/historique`),
    enabled: !!plante,
  });

export const useCapteurs = (zone?: string) =>
  useQuery({
    queryKey: ["capteurs", zone],
    queryFn: () => api<Capteur[]>("/capteurs", { params: { zone } }),
  });
export const useActionneurs = (zone?: string) =>
  useQuery({
    queryKey: ["actionneurs", zone],
    queryFn: () => api<Actionneur[]>("/actionneurs", { params: { zone } }),
  });
export const useCameras = (zone?: string) =>
  useQuery({
    queryKey: ["cameras", zone],
    queryFn: () => api<Camera[]>("/cameras", { params: { zone } }),
  });
export const useNoeuds = () =>
  useQuery({ queryKey: ["noeuds"], queryFn: () => api<Noeud[]>("/noeuds") });

/** Health of the server (docs/18 A5, screen « Système »): its 503 (database down) still
 * carries the report. Refreshed every 10 s. */
export const useHealth = () =>
  useQuery({
    queryKey: ["health"],
    queryFn: () => api<Health>("/health", { ok: [503] }),
    refetchInterval: 10_000,
  });

export const useCoherence = () =>
  useQuery({
    queryKey: ["config", "coherence"],
    queryFn: () => api<Coherence>("/config/coherence"),
  });
export const useConfigDiff = (enabled: boolean) =>
  useQuery({
    queryKey: ["config", "diff"],
    queryFn: () => api<ConfigDiff>("/config/diff"),
    enabled,
  });

export const useTableau = (zone?: string) =>
  useQuery({
    queryKey: ["tableau", zone],
    queryFn: () => api<Tableau>(`/zones/${zone}/tableau`),
    enabled: !!zone,
    refetchInterval: 60_000,
  });

export const useMesures = (params: Params, enabled = true) =>
  useQuery({
    queryKey: ["mesures", params],
    queryFn: () => api<Mesures>("/mesures", { params }),
    enabled,
  });

export const useVision = (params: Params, enabled = true) =>
  useQuery({
    queryKey: ["vision", params],
    queryFn: () => api<VisionDetail[]>("/vision", { params }),
    enabled,
  });

export const useConsommation = (params: Params) =>
  useQuery({
    queryKey: ["consommation", params],
    queryFn: () => api<Consommation>("/consommation", { params }),
  });

export const useRecoltes = (params: Params = {}) =>
  useQuery({
    queryKey: ["recoltes", params],
    queryFn: () => api<Recolte[]>("/recoltes", { params }),
  });

// Leaf wetness observations and the threshold they give (docs/22 L6).
export const useHumectation = (zone?: string) =>
  useQuery({
    queryKey: ["humectation", "liste", zone],
    queryFn: () => api<Humectation[]>("/humectation", { params: { zone, limit: 6 } }),
    enabled: !!zone,
  });
export const useCalibrationHumectation = (zone?: string) =>
  useQuery({
    queryKey: ["humectation", "calibration", zone],
    queryFn: () => api<CalibrationHumectation>("/humectation/calibration", { params: { zone } }),
    enabled: !!zone,
  });

// Weighed pots and the calibration of their soil probe (docs/22 L10).
export const useEtalonnageSol = (emplacement: string, reglages: Params = {}) =>
  useQuery({
    queryKey: ["pesees", emplacement, reglages],
    queryFn: () => api<EtalonnageSol>("/pesees", { params: { emplacement, ...reglages } }),
    placeholderData: keepPreviousData, // the form stays while a setting is typed
  });

export const useAlertes = (params: Params = {}) =>
  useQuery({ queryKey: ["alertes", params], queryFn: () => api<Alerte[]>("/alertes", { params }) });

export const useDecisions = (params: Params, enabled = true) =>
  useQuery({
    queryKey: ["decisions", params],
    queryFn: () => api<DecisionSummary[]>("/decisions", { params }),
    enabled,
  });

/** Time of the greenhouse (ms), read once when the page opens or `cle` changes: a scenario or a
 * frozen history does not run on the clock of the browser. `undefined` while loading. */
export function useMaintenant(cle = ""): number | undefined {
  const { data } = useQuery({
    queryKey: ["horloge", cle],
    queryFn: () =>
      api<{ maintenant: string }>("/horloge")
        .then((h) => new Date(h.maintenant).getTime())
        .catch(() => Date.now()),
    staleTime: Infinity,
    gcTime: 0,
  });
  return data;
}

export const useDecision = (id?: string) =>
  useQuery({
    queryKey: ["decisions", "fiche", id],
    queryFn: () => api<DecisionRecord>(`/decisions/${id}`),
    enabled: !!id,
  });

export const useArbre = (params: Params, enabled = true) =>
  useQuery({
    queryKey: ["arbre", params],
    queryFn: () => api<TreeNode>("/actions/arbre", { params }),
    enabled,
  });

export const useConversations = () =>
  useQuery({
    queryKey: ["conversations"],
    queryFn: () => api<Conversation[]>("/agent/conversations"),
    retry: false,
  });
export const useAgentStatut = () =>
  useQuery({
    queryKey: ["agent", "statut"],
    queryFn: () => api<{ disponible: boolean; modele: string | null }>("/agent/statut"),
    refetchInterval: 60_000,
  });
/** Answers of the user to the proposals of the agent, last 30 days (docs/11 §6). */
export const useBilanAgent = () =>
  useQuery({
    queryKey: ["agent", "bilan"],
    queryFn: () => api<BilanPropositions>("/agent/bilan"),
  });
export const useConversation = (id?: string | null) =>
  useQuery({
    queryKey: ["conversations", id],
    queryFn: () => api<ConversationDetail>(`/agent/conversations/${id}`),
    enabled: !!id,
  });

export const useAuth = () =>
  useQuery({
    queryKey: ["auth"],
    queryFn: () => api<{ requise: boolean; utilisateur: string | null }>("/auth"),
    staleTime: Infinity,
  });

// --- mutations ----------------------------------------------------------------------

/** A mutation that invalidates the given query prefixes on success. */
export function useApiMutation<TVars, TOut = unknown>(
  fn: (vars: TVars) => Promise<TOut>,
  invalidate: QueryKey[],
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => invalidate.forEach((queryKey) => qc.invalidateQueries({ queryKey })),
  });
}

const RECOLTE: QueryKey[] = [["recoltes"], ["consommation"]];
export const useCreateRecolte = () =>
  useApiMutation((body: Schemas["RecolteIn"]) => api<Recolte>("/recoltes", { body }), RECOLTE);
const HUMECTATION: QueryKey[] = [["humectation"]];
export const useCreateHumectation = () =>
  useApiMutation(
    (body: Schemas["HumectationIn"]) => api<Humectation>("/humectation", { body }),
    HUMECTATION,
  );
export const useDeleteHumectation = () =>
  useApiMutation((id: number) => api(`/humectation/${id}`, { method: "DELETE" }), HUMECTATION);
export const useAppliquerHumectation = () =>
  useApiMutation(
    (zone: string) => api<CalibrationHumectation>("/humectation/appliquer", { body: { zone } }),
    [...HUMECTATION, ["serres"], ["config"]],
  );
const PESEES: QueryKey[] = [["pesees"]];
export const useCreatePesee = () =>
  useApiMutation((body: Schemas["PeseeIn"]) => api<EtalonnageSol>("/pesees", { body }), PESEES);
export const useDeletePesee = () =>
  useApiMutation((id: number) => api(`/pesees/${id}`, { method: "DELETE" }), PESEES);
export const useAppliquerEtalonnageSol = () =>
  useApiMutation(
    (body: Schemas["AppliquerSolIn"]) => api<EtalonnageSol>("/pesees/appliquer", { body }),
    [...PESEES, ["serres"], ["config"]],
  );
export const useRetirerEtalonnageSol = () =>
  useApiMutation(
    (emplacement: string) => api(`/pesees/etalonnage/${emplacement}`, { method: "DELETE" }),
    [...PESEES, ["serres"], ["config"]],
  );
export const useDeleteRecolte = () =>
  useApiMutation((id: number) => api(`/recoltes/${id}`, { method: "DELETE" }), RECOLTE);

const STRUCTURE: QueryKey[] = [
  ["plan"],
  ["zones"],
  ["plantes"],
  ["capteurs"],
  ["config"],
  ["emplacements"],
];

export const useCreateZone = () =>
  useApiMutation((body: Schemas["ZoneIn"]) => api<Zone>("/zones", { body }), STRUCTURE);
export const useUpdateZone = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["ZonePatch"] & { id: string }) =>
      api<Zone>(`/zones/${id}`, { method: "PATCH", body }),
    STRUCTURE,
  );
export const useDeleteZone = () =>
  useApiMutation((id: string) => api(`/zones/${id}`, { method: "DELETE" }), STRUCTURE);

export const useCreateEmplacement = () =>
  useApiMutation(
    (body: Schemas["EmplacementIn"]) => api<Emplacement>("/emplacements", { body }),
    STRUCTURE,
  );
export const useUpdateEmplacement = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["EmplacementPatch"] & { id: string }) =>
      api<Emplacement>(`/emplacements/${id}`, { method: "PATCH", body }),
    [...STRUCTURE, ["pesees"]], // the water content depends on the volume of the container
  );
export const useDeleteEmplacement = () =>
  useApiMutation((id: string) => api(`/emplacements/${id}`, { method: "DELETE" }), STRUCTURE);

export const useCreatePlante = () =>
  useApiMutation((body: Schemas["PlanteIn"]) => api<Plante>("/plantes", { body }), STRUCTURE);
export const useUpdatePlante = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["PlantePatch"] & { id: string }) =>
      api<Plante>(`/plantes/${id}`, { method: "PATCH", body }),
    STRUCTURE,
  );
export const useDeplacerPlante = () =>
  useApiMutation(
    ({ id, emplacement }: { id: string; emplacement: string | null }) =>
      api<Plante>(`/plantes/${id}/deplacer`, { body: { emplacement } }),
    STRUCTURE,
  );

export const usePublier = () =>
  useApiMutation(
    () => api<Publication>("/config/publier", { method: "POST" }),
    [["config"], ["serres"]],
  );

// Rules editor (docs/18 U8): one draft per document, checked, compared, then published.
export const useEtatRegles = (doc: DocumentRegles) =>
  useQuery({ queryKey: ["regles", doc], queryFn: () => api<EtatRegles>(`/regles/${doc}`) });
export const useVersionsRegles = (doc: DocumentRegles) =>
  useQuery({
    queryKey: ["regles", doc, "versions"],
    queryFn: () => api<VersionRegles[]>(`/regles/${doc}/versions`),
  });
const saveDraft = (doc: DocumentRegles, contenu: string) =>
  api<EtatRegles>(`/regles/${doc}/brouillon`, { method: "PUT", body: { contenu } });
export const useEnregistrerRegles = (doc: DocumentRegles) =>
  useApiMutation((contenu: string) => saveDraft(doc, contenu), [["regles", doc]]);
export const useAbandonnerRegles = (doc: DocumentRegles) =>
  useApiMutation(
    () => api<EtatRegles>(`/regles/${doc}/brouillon`, { method: "DELETE" }),
    [["regles", doc]],
  );
export const useVerifierRegles = (doc: DocumentRegles) =>
  useMutation({
    mutationFn: (contenu: string) =>
      api<VerificationRegles>(`/regles/${doc}/verifier`, { body: { contenu } }),
  });
/** Saves the draft, then compares it with the published version. */
export const useDiffRegles = (doc: DocumentRegles) =>
  useApiMutation(
    async (contenu: string) => {
      await saveDraft(doc, contenu);
      return api<DiffRegles>(`/regles/${doc}/diff`);
    },
    [["regles", doc]],
  );
/** Saves the draft, then publishes it (refused with its errors: 422). */
export const usePublierRegles = (doc: DocumentRegles) =>
  useApiMutation(
    async (contenu: string) => {
      await saveDraft(doc, contenu);
      return api<PublicationRegles>(`/regles/${doc}/publier`, { method: "POST" });
    },
    [["regles", doc], ["config"], ["serres"], ["recettes"]],
  );
export const versionRegles = (doc: DocumentRegles, version: number) =>
  api<ContenuVersionRegles>(`/regles/${doc}/versions/${version}`);

export const useUpdateCapteur = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["CapteurPatch"] & { id: string }) =>
      api<Capteur>(`/capteurs/${encodeURIComponent(id)}`, { method: "PATCH", body }),
    [["capteurs"], ["config"], ["plan"]],
  );
export const useUpdateActionneur = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["ActionneurPatch"] & { id: string }) =>
      api<Actionneur>(`/actionneurs/${id}`, { method: "PATCH", body }),
    [["actionneurs"], ["config"]],
  );
export const useCreateCapteur = () =>
  useApiMutation(
    (body: Schemas["CapteurIn"]) => api<Capteur>("/capteurs", { body }),
    [["capteurs"], ["config"], ["plan"]],
  );
export const useDeleteCapteur = () =>
  useApiMutation(
    (id: string) => api(`/capteurs/${encodeURIComponent(id)}`, { method: "DELETE" }),
    [["capteurs"], ["config"], ["plan"]],
  );
export const useCreateActionneur = () =>
  useApiMutation(
    (body: Schemas["ActionneurIn"]) => api<Actionneur>("/actionneurs", { body }),
    [["actionneurs"], ["config"]],
  );
export const useDeleteActionneur = () =>
  useApiMutation(
    (id: string) => api(`/actionneurs/${id}`, { method: "DELETE" }),
    [["actionneurs"], ["config"]],
  );
export const useCreateCamera = () =>
  useApiMutation(
    (body: Schemas["CameraIn"]) => api<Camera>("/cameras", { body }),
    [["cameras"], ["config"], ["plan"]],
  );
export const useUpdateCamera = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["CameraPatch"] & { id: string }) =>
      api<Camera>(`/cameras/${id}`, { method: "PATCH", body }),
    [["cameras"], ["plan"]],
  );
export const useDeleteCamera = () =>
  useApiMutation(
    (id: string) => api(`/cameras/${id}`, { method: "DELETE" }),
    [["cameras"], ["config"], ["plan"]],
  );
export const useUpdateCuve = () =>
  useApiMutation(
    ({ id, ...body }: Schemas["CuvePatch"] & { id: string }) =>
      api<Cuve>(`/cuves/${id}`, { method: "PATCH", body }),
    [["cuves"]],
  );

export const useSetRegions = () =>
  useApiMutation(
    ({ camera, regions }: { camera: string; regions: Schemas["Region"][] }) =>
      api<Camera>(`/cameras/${camera}/regions`, { method: "PUT", body: { regions } }),
    [["cameras"], ["plan"], ["config"]],
  );

export const useAcquitter = () =>
  useApiMutation(
    (id: string) => api<Alerte>(`/alertes/${id}/acquitter`, { method: "POST" }),
    [["alertes"], ["tableau"]],
  );

const DECISIONS: QueryKey[] = [
  ["decisions"],
  ["tableau"],
  ["arbre"],
  ["conversations"],
  ["agent", "bilan"],
];

export const useRepondre = () =>
  useApiMutation(
    ({
      id,
      verbe,
      commentaire,
    }: {
      id: string;
      verbe: "valider" | "rejeter";
      commentaire?: string;
    }) =>
      api<DecisionSummary>(`/decisions/${id}/${verbe}`, {
        body: { commentaire: commentaire || null },
      }),
    DECISIONS,
  );

export const useActionManuelle = () =>
  useApiMutation(
    (body: Schemas["Manuelle"]) => api("/actions/manuelle", { body }),
    [...DECISIONS, ["actionneurs"]],
  );
