// Zod schemas of the forms (docs/18 U1). Each one is checked against the request body of
// the API in openapi.json by formulaires.test.ts: a form never accepts what the API refuses.
import { z } from "zod";
import { MODES_CULTURE } from "./format";

/** POST /api/actions/manuelle (Manuelle). */
export const commandeSchema = z
  .object({
    action: z.enum(["on", "off", "pwm"]),
    valeur: z.union([z.coerce.number().min(0).max(100), z.literal("")]).optional(),
    duree_s: z.union([z.coerce.number().positive("durée > 0"), z.literal("")]).optional(),
    justification: z.string().trim().min(1, "justification obligatoire"),
  })
  .refine((f) => f.action !== "pwm" || (f.valeur !== "" && f.valeur !== undefined), {
    message: "valeur PWM (0–100 %) requise",
    path: ["valeur"],
  });

/** POST /api/plantes (PlanteIn). */
export const planteSchema = z.object({
  espece: z.string().min(1, "espèce requise").max(64),
  variete: z.string().max(128).optional(),
  recette_id: z.string().optional(),
  stade: z.string().min(1, "stade requis").max(16),
  date_plantation: z.string().optional(),
  prioritaire: z.boolean(),
});

/** POST /api/emplacements (EmplacementIn, contenant: ContenantIn). */
export const emplacementSchema = z.object({
  code: z.string().regex(/^[A-Za-z0-9]{1,12}$/, "lettres et chiffres, ex. B3"),
  mode_culture: z.enum(MODES_CULTURE),
  contenant_type: z.string().max(32).optional(),
  volume_l: z.union([z.coerce.number().positive("volume > 0"), z.literal("")]).optional(),
  materiau: z.string().max(32).optional(),
});

/** POST /api/recoltes (RecolteIn). */
export const recolteSchema = z.object({
  plante_id: z.string().min(1, "plante requise").max(64),
  masse_g: z.coerce.number().positive("masse > 0").max(100_000, "100 kg au plus"),
  jour: z.string().optional(),
  notes: z.string().max(500).optional(),
});

/** POST /api/zones (ZoneIn). */
export const zoneSchema = z.object({
  nom: z.string().max(128),
  jour_debut: z.string().regex(/^\d{2}:\d{2}$/, "HH:MM"),
});
