// The zod schemas of the forms against the request bodies of openapi.json (docs/18 U1): every
// field of a form exists in the body it fills, with constraints at least as strict as the
// API's (a form never accepts what the API refuses), and every required field of the body is
// either in the form or filled by the code.
import { describe, expect, it } from "vitest";
import { z } from "zod";
import openapi from "@/api/openapi.json";
import {
  commandeSchema,
  emplacementSchema,
  planteSchema,
  recolteSchema,
  zoneSchema,
} from "./formulaires";

type Json = Record<string, unknown>;
const SCHEMAS = (openapi as unknown as { components: { schemas: Record<string, Json> } }).components
  .schemas;

interface Contrat {
  schema: z.ZodTypeAny;
  corps: string; // request body schema in openapi.json
  champs: Record<string, string>; // form field -> body property ("contenant.type" when nested)
  fournis?: string[]; // required body properties filled by the code (zone, emplacement…)
  siNonVide?: string[]; // form fields sent only when non empty (`|| null`): no minLength check
}

const CONTRATS: Record<string, Contrat> = {
  commande: {
    schema: commandeSchema,
    corps: "Manuelle",
    champs: {
      action: "action",
      valeur: "valeur",
      duree_s: "duree_s",
      justification: "justification",
    },
    fournis: ["zone", "actionneur"],
  },
  plante: {
    schema: planteSchema,
    corps: "PlanteIn",
    champs: {
      espece: "espece",
      variete: "variete",
      recette_id: "recette_id",
      stade: "stade",
      date_plantation: "date_plantation",
      prioritaire: "prioritaire",
    },
    siNonVide: ["variete", "recette_id", "date_plantation"],
  },
  emplacement: {
    schema: emplacementSchema,
    corps: "EmplacementIn",
    champs: {
      code: "code",
      mode_culture: "mode_culture",
      contenant_type: "contenant.type",
      volume_l: "contenant.volume_l",
      materiau: "contenant.materiau",
    },
    fournis: ["zone_id"],
    siNonVide: ["contenant_type", "materiau"],
  },
  recolte: {
    schema: recolteSchema,
    corps: "RecolteIn",
    champs: { plante_id: "plante_id", masse_g: "masse_g", jour: "jour", notes: "notes" },
    siNonVide: ["jour", "notes"],
  },
  zone: { schema: zoneSchema, corps: "ZoneIn", champs: { nom: "nom", jour_debut: "jour_debut" } },
};

// --- OpenAPI side ---

function deref(s: Json): Json {
  const ref = s.$ref as string | undefined;
  return ref ? SCHEMAS[ref.split("/").pop()!] : s;
}

/** The non-null branch of a property (`anyOf: [T, null]`), references resolved. */
function nonNull(s: Json): Json {
  const any = s.anyOf as Json[] | undefined;
  if (!any) return deref(s);
  const branches = any.filter((b) => b.type !== "null");
  if (branches.length !== 1) throw new Error(`anyOf ambigu : ${JSON.stringify(s)}`);
  return deref(branches[0]);
}

function apiProperty(corps: string, path: string): Json | undefined {
  let s: Json = SCHEMAS[corps];
  for (const key of path.split(".")) {
    const props = s?.properties as Record<string, Json> | undefined;
    if (!props?.[key]) return undefined;
    s = nonNull(props[key]);
  }
  return s;
}

// --- zod side (zod 3 definitions) ---

interface Regle {
  type: "string" | "number" | "enum" | "boolean" | "?";
  min?: number;
  max?: number;
  minExclusif?: boolean;
  regex?: string;
  valeurs?: string[];
}

function unwrap(t: z.ZodTypeAny): z.ZodTypeAny {
  for (;;) {
    if (t instanceof z.ZodOptional || t instanceof z.ZodNullable) t = t.unwrap();
    else if (t instanceof z.ZodDefault) t = t._def.innerType;
    else if (t instanceof z.ZodEffects) t = t.innerType();
    else if (t instanceof z.ZodUnion) {
      // `z.literal("")` is the empty input of an optional field, sent as null
      const opts = (t.options as z.ZodTypeAny[]).filter(
        (o) => !(o instanceof z.ZodLiteral && o.value === ""),
      );
      if (opts.length !== 1) return t;
      t = opts[0];
    } else return t;
  }
}

function regle(field: z.ZodTypeAny): Regle {
  const t = unwrap(field);
  if (t instanceof z.ZodString) {
    const r: Regle = { type: "string" };
    for (const c of t._def.checks) {
      if (c.kind === "min") r.min = Math.max(r.min ?? 0, c.value);
      if (c.kind === "max") r.max = Math.min(r.max ?? Infinity, c.value);
      if (c.kind === "regex") r.regex = c.regex.source;
    }
    return r;
  }
  if (t instanceof z.ZodNumber) {
    const r: Regle = { type: "number" };
    for (const c of t._def.checks) {
      if (c.kind === "min") [r.min, r.minExclusif] = [c.value, !c.inclusive];
      if (c.kind === "max") r.max = c.value;
    }
    return r;
  }
  if (t instanceof z.ZodEnum) return { type: "enum", valeurs: [...t.options] as string[] };
  if (t instanceof z.ZodBoolean) return { type: "boolean" };
  return { type: "?" };
}

function shape(schema: z.ZodTypeAny): Record<string, z.ZodTypeAny> {
  const t = unwrap(schema);
  if (!(t instanceof z.ZodObject)) throw new Error("schéma de formulaire sans objet");
  return t.shape as Record<string, z.ZodTypeAny>;
}

// --- comparison ---

function ecartsChamp(c: Contrat, name: string, r: Regle, api: Json, path: string): string[] {
  const out: string[] = [];
  const where = `${name} → ${c.corps}.${path}`;
  if (api.enum) {
    const extra = (r.valeurs ?? []).filter((v) => !(api.enum as string[]).includes(v));
    if (r.type !== "enum") out.push(`${where} : l'API attend une énumération`);
    else if (extra.length) out.push(`${where} : valeurs refusées par l'API : ${extra}`);
    return out;
  }
  const apiType = api.type === "integer" ? "number" : api.type;
  if (r.type !== apiType) out.push(`${where} : type ${r.type}, l'API attend ${api.type}`);
  if (typeof api.maxLength === "number" && !(r.max !== undefined && r.max <= api.maxLength))
    out.push(`${where} : longueur max ${r.max ?? "aucune"}, l'API ${api.maxLength}`);
  if (
    typeof api.minLength === "number" &&
    !c.siNonVide?.includes(name) &&
    (r.min ?? 0) < api.minLength
  )
    out.push(`${where} : longueur min ${r.min ?? 0}, l'API ${api.minLength}`);
  if (typeof api.pattern === "string" && r.regex !== api.pattern)
    out.push(`${where} : motif ${r.regex ?? "aucun"}, l'API ${api.pattern}`);
  if (typeof api.minimum === "number" && !(r.min !== undefined && r.min >= api.minimum))
    out.push(`${where} : minimum ${r.min ?? "aucun"}, l'API ${api.minimum}`);
  if (typeof api.exclusiveMinimum === "number") {
    const m = api.exclusiveMinimum;
    const ok = r.min !== undefined && (r.min > m || (r.min === m && r.minExclusif));
    if (!ok) out.push(`${where} : doit être > ${m}`);
  }
  if (typeof api.maximum === "number" && !(r.max !== undefined && r.max <= api.maximum))
    out.push(`${where} : maximum ${r.max ?? "aucun"}, l'API ${api.maximum}`);
  return out;
}

function ecarts(c: Contrat): string[] {
  const out: string[] = [];
  const champs = shape(c.schema);
  for (const name of Object.keys(champs)) {
    if (!(name in c.champs)) out.push(`${name} : champ du formulaire sans correspondance`);
  }
  for (const [name, path] of Object.entries(c.champs)) {
    const api = apiProperty(c.corps, path);
    if (!champs[name]) out.push(`${name} : absent du formulaire`);
    else if (!api) out.push(`${name} : ${c.corps}.${path} n'existe pas dans l'API`);
    else out.push(...ecartsChamp(c, name, regle(champs[name]), api, path));
  }
  const required = (SCHEMAS[c.corps].required as string[] | undefined) ?? [];
  const covered = new Set([
    ...Object.values(c.champs).map((p) => p.split(".")[0]),
    ...(c.fournis ?? []),
  ]);
  for (const req of required) {
    if (!covered.has(req))
      out.push(`${c.corps}.${req} obligatoire, ni dans le formulaire ni fourni`);
  }
  return out;
}

describe("formulaires contre openapi.json (U1)", () => {
  it.each(Object.entries(CONTRATS))("%s", (_, contrat) => {
    expect(SCHEMAS[contrat.corps], contrat.corps).toBeDefined();
    expect(ecarts(contrat)).toEqual([]);
  });

  it("repère un formulaire plus laxiste que l'API", () => {
    const laxiste = z.object({
      espece: z.string().max(200), // API: 1..64
      stade: z.string().min(1).max(16),
      code: z.string(),
    });
    const out = ecarts({
      schema: laxiste,
      corps: "PlanteIn",
      champs: { espece: "espece", stade: "stade", code: "code" },
    });
    expect(out).toEqual([
      "espece → PlanteIn.espece : longueur max 200, l'API 64",
      "espece → PlanteIn.espece : longueur min 0, l'API 1",
      "code : PlanteIn.code n'existe pas dans l'API",
    ]);
    const enumLarge = ecarts({
      schema: z.object({ mode_culture: z.enum(["terre", "lune"]), code: z.string().regex(/x/) }),
      corps: "EmplacementIn",
      champs: { mode_culture: "mode_culture", code: "code" },
      fournis: ["zone_id"],
    });
    expect(enumLarge).toEqual([
      "mode_culture → EmplacementIn.mode_culture : valeurs refusées par l'API : lune",
      "code → EmplacementIn.code : motif x, l'API ^[A-Za-z0-9]{1,12}$",
    ]);
    const volume = ecarts({
      schema: z.object({ v: z.coerce.number().min(0) }),
      corps: "EmplacementIn",
      champs: { v: "contenant.volume_l" },
    });
    expect(volume).toContain("v → EmplacementIn.contenant.volume_l : doit être > 0");
    expect(volume).toContain("EmplacementIn.code obligatoire, ni dans le formulaire ni fourni");
  });
});
