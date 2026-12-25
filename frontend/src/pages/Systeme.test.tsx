import { screen, waitFor, within } from "@testing-library/react";
import type { BilanPropositions, Health } from "@/api/types";
import { appels, mockApi, renderWithProviders } from "@/test-utils";
import { fmtAge, fmtEur, part, Systeme } from "./Systeme";

const health: Health = {
  ok: true,
  problemes: [],
  maintenant: "2026-07-15T10:05:00Z",
  base: { ok: true, erreur: null },
  broker: { mode: "broker", connecte: true },
  noeuds: [
    {
      id: "esp32-01",
      status: "online",
      en_ligne: true,
      dernier_message: "2026-07-15T10:04:48Z",
      age_s: 12,
      zones: ["z1"],
    },
    {
      id: "esp32-04",
      status: "offline",
      en_ligne: false,
      dernier_message: null,
      age_s: null,
      zones: ["z1"],
    },
  ],
  controleur: {
    status: "online",
    ts: "2026-07-15T10:04:52Z",
    age_s: 8,
    depuis: "2026-07-15T08:00:00Z",
    ticks: 750,
    erreurs: 2,
    duree_tick_s: 0.042,
  },
  ingestion: {
    source: "mqtt",
    ts: "2026-07-15T10:04:55Z",
    age_s: 5,
    recus: 1200,
    rejets: 3,
    ecrits: 1180,
    perdus: 0,
    file: 20,
  },
  simulation: null,
  agent: {
    disponible: true,
    modele: "claude-sonnet-5-5",
    tokens_24h: 150000,
    budget_jour: 3000000,
    cout_24h_eur: 0.42,
    tokens_sans_prix: 0,
    budget_jour_eur: 5,
  },
};

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const compte = { en_attente: 0, expirees: 0, bloquees: 0 };
const vide: BilanPropositions = {
  ...compte,
  total: 0,
  validees: 0,
  rejetees: 0,
  taux: null,
  debut: "2026-06-15T10:05:00Z",
  jours: 30,
  par_outil: [],
};

afterEach(() => vi.unstubAllGlobals());

test("shows the server, the controller, the ingestion, the agent and the nodes", async () => {
  const fetch = mockApi({ "/health": health, "/agent/bilan": vide });
  renderWithProviders(<Systeme />);

  expect(await screen.findByText("tout va bien")).toBeInTheDocument();
  expect(String(fetch.mock.calls[0][0])).toMatch(/\/api\/health$/);
  expect(await screen.findByText("Aucune proposition depuis 30 jours.")).toBeInTheDocument();
  expect(screen.getByText("joignable")).toBeInTheDocument();
  expect(screen.getByText("connecté")).toBeInTheDocument();
  expect(screen.getByText("750")).toBeInTheDocument(); // ticks
  expect(screen.getByText("42 ms")).toBeInTheDocument(); // last tick
  expect(screen.getByText("il y a 8 s")).toBeInTheDocument();
  expect(screen.getByText("20")).toBeInTheDocument(); // queue of the ingestion
  expect(screen.getByText("par MQTT")).toBeInTheDocument();
  expect(screen.getByRole("meter", { name: "Budget journalier consommé" })).toHaveAttribute(
    "aria-valuenow",
    "5",
  );
  expect(screen.getByText("0,42 €")).toBeInTheDocument(); // cost over 24 h (docs/18 G3)
  expect(screen.getByText("5,00 €")).toBeInTheDocument();
  expect(screen.getByRole("meter", { name: "Budget en euros consommé" })).toHaveAttribute(
    "aria-valuenow",
    "8",
  );
  expect(screen.queryByText(/sans tarif connu/)).not.toBeInTheDocument();

  const rows = screen.getAllByRole("row");
  const n1 = rows.find((r) => within(r).queryByText("esp32-01"))!;
  expect(within(n1).getByText("en ligne")).toBeInTheDocument();
  expect(within(n1).getByText("12 s")).toBeInTheDocument();
  const n4 = rows.find((r) => within(r).queryByText("esp32-04"))!;
  expect(within(n4).getByText("hors ligne")).toBeInTheDocument();
  // Notifications of the critical alerts (docs/18 U6): jsdom has no service worker.
  expect(screen.getByText("Notifications des alertes critiques")).toBeInTheDocument();
  expect(await screen.findByText("non pris en charge")).toBeInTheDocument();
});

test("a database down (503) still shows the report and its problems", async () => {
  const down: Health = {
    ...health,
    ok: false,
    problemes: ["base de données injoignable", "ingestion : 4 lignes perdues"],
    base: { ok: false, erreur: "OperationalError: base arrêtée" },
    noeuds: [],
    controleur: null,
    ingestion: { ...health.ingestion!, perdus: 4 },
  };
  const fetch = mockApi({ "/health": () => json(down, 503) });
  renderWithProviders(<Systeme />);

  expect(await screen.findByText("2 problèmes")).toBeInTheDocument();
  const alert = screen.getByRole("alert");
  expect(within(alert).getByText("base de données injoignable")).toBeInTheDocument();
  expect(screen.getByText("injoignable")).toBeInTheDocument();
  expect(screen.getByText("OperationalError: base arrêtée")).toBeInTheDocument();
  expect(screen.getByText(/Aucune nouvelle du contrôleur/)).toBeInTheDocument();
  expect(screen.getByText("Aucun nœud connu.")).toBeInTheDocument();
  expect(appels(fetch, /\/agent\/bilan$/)).toHaveLength(0); // no database, no question
});

test("the answers to the proposals of the agent (docs/11 §6)", async () => {
  mockApi({
    "/health": health,
    "/agent/bilan": {
      ...vide,
      total: 8,
      validees: 3,
      rejetees: 2,
      expirees: 3,
      bloquees: 1,
      taux: 0.6,
      par_outil: [
        { ...compte, outil: "proposer_action", total: 4, validees: 3, rejetees: 1, taux: 0.75 },
        { ...compte, outil: "proposer_consigne", total: 1, validees: 0, rejetees: 1, taux: 0 },
        {
          ...compte,
          outil: "proposer_etat_plante",
          total: 3,
          validees: 0,
          rejetees: 0,
          taux: null,
        },
      ],
    } satisfies BilanPropositions,
  });
  renderWithProviders(<Systeme />);
  const valeur = async (label: string) =>
    (await screen.findByText(label)).parentElement!.querySelector("dd")!.textContent;
  expect(await valeur("Propositions validées sur 30 j")).toBe("60 % (3 sur 5)");
  expect(await valeur("Actions")).toBe("75 % (3 sur 4)");
  expect(await valeur("Consignes")).toBe("0 % (0 sur 1)");
  expect(await valeur("États de plante")).toBe("— (0 sur 0)");
  expect(await valeur("Validées puis bloquées (sécurité)")).toBe("1");
  expect(await valeur("Expirées sans réponse")).toBe("3");
  expect(screen.queryByText("En attente")).not.toBeInTheDocument();
  const lien = screen.getByRole("link", { name: /motifs de rejet/ });
  expect(new URL(lien.getAttribute("href")!, "http://x").searchParams.get("periode")).toBe("30 j");
});

test("refreshed periodically", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const fetch = mockApi({ "/health": health, "/agent/bilan": vide });
    const lectures = () => appels(fetch, /\/health$/).length;
    renderWithProviders(<Systeme />);
    await screen.findByText("tout va bien");
    expect(lectures()).toBe(1);
    await vi.advanceTimersByTimeAsync(10_500);
    await waitFor(() => expect(lectures()).toBe(2));
  } finally {
    vi.useRealTimers();
  }
});

test("an error other than 503 is shown", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockImplementation(() => Promise.resolve(json({ detail: "authentification requise" }, 401))),
  );
  renderWithProviders(<Systeme />);
  expect(await screen.findByText("authentification requise")).toBeInTheDocument();
});

test("age format", () => {
  expect(fmtAge(null)).toBe("—");
  expect(fmtAge(0.2)).toBe("< 1 s");
  expect(fmtAge(45)).toBe("45 s");
  expect(fmtAge(600)).toBe("10 min");
});

test("cost in euros and share of a budget", () => {
  expect(fmtEur(0.4234)).toBe("0,42 €");
  expect(fmtEur(null)).toBe("—");
  expect(part(2.5, 5)).toBe(0.5);
  expect(part(2.5, null)).toBeNull(); // no budget in euros
  expect(part(undefined, 5)).toBeNull();
});
