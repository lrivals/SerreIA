import { screen, waitFor, within } from "@testing-library/react";
import type { Health } from "@/api/types";
import { renderWithProviders } from "@/test-utils";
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

afterEach(() => vi.unstubAllGlobals());

test("shows the server, the controller, the ingestion, the agent and the nodes", async () => {
  const fetch = vi.fn().mockImplementation(() => Promise.resolve(json(health)));
  vi.stubGlobal("fetch", fetch);
  renderWithProviders(<Systeme />);

  expect(await screen.findByText("tout va bien")).toBeInTheDocument();
  expect(String(fetch.mock.calls[0][0])).toMatch(/\/api\/health$/);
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
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(() => Promise.resolve(json(down, 503))),
  );
  renderWithProviders(<Systeme />);

  expect(await screen.findByText("2 problèmes")).toBeInTheDocument();
  const alert = screen.getByRole("alert");
  expect(within(alert).getByText("base de données injoignable")).toBeInTheDocument();
  expect(screen.getByText("injoignable")).toBeInTheDocument();
  expect(screen.getByText("OperationalError: base arrêtée")).toBeInTheDocument();
  expect(screen.getByText(/Aucune nouvelle du contrôleur/)).toBeInTheDocument();
  expect(screen.getByText("Aucun nœud connu.")).toBeInTheDocument();
});

test("refreshed periodically", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const fetch = vi.fn().mockImplementation(() => Promise.resolve(json(health)));
    vi.stubGlobal("fetch", fetch);
    renderWithProviders(<Systeme />);
    await screen.findByText("tout va bien");
    expect(fetch).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(10_500);
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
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
