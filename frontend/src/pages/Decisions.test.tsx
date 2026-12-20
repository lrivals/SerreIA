import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { DecisionSummary, Zone } from "@/api/types";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { Decisions } from "./Decisions";

const zones: Zone[] = [
  {
    id: "z1",
    serre_id: "s1",
    nom: "Tomates",
    cuve_id: null,
    jour_debut: "06:00",
    presence_autorisee: null,
    disposition: null,
  },
];

const decision = (id: string, extra: Partial<DecisionSummary>): DecisionSummary => ({
  id,
  ts: "2026-10-12T08:00:00Z",
  zone: "z1",
  emplacements: [],
  niveau: "1",
  origine: "regles",
  regle: { id: "arrosage.substrat", version: 1 },
  type: "routine",
  statut: "executee",
  explication: "substrat sec",
  actions: [],
  expire: null,
  ...extra,
});

const decisions = [
  decision("dec-1", { emplacements: ["z1-A1"], explication: "humidité du substrat basse" }),
  decision("dec-2", {
    niveau: "agent",
    type: "exceptionnelle",
    statut: "proposee",
    regle: { id: "agent.action", version: 1 },
    explication: "HR > 90 % sur z1-B2",
    emplacements: ["z1-B2"],
  }),
];

const MAINTENANT = "2026-10-12T12:00:00Z";

afterEach(() => vi.unstubAllGlobals());

test("the log over 7 days of the greenhouse clock, one row per decision", async () => {
  const fetch = mockApi({
    "/zones": zones,
    "/horloge": { maintenant: MAINTENANT },
    "/decisions": decisions,
  });
  renderWithProviders(<Decisions />);

  const lien = await screen.findByRole("link", { name: "humidité du substrat basse" });
  expect(lien).toHaveAttribute("href", "/decisions/dec-1");
  const [{ url }] = appels(fetch, /\/decisions$/);
  expect(url.searchParams.get("debut")).toBe("2026-10-05T12:00:00.000Z");
  expect(url.searchParams.get("limit")).toBe("1000");
  expect(url.searchParams.has("zone")).toBe(false);

  const rows = screen.getAllByRole("row").slice(1); // sans l'en-tête
  expect(rows).toHaveLength(2);
  expect(within(rows[1]).getByText("agent.action")).toBeInTheDocument();
  expect(within(rows[1]).getByText("exceptionnelle")).toBeInTheDocument();
});

test("filters: on the server (status, period) and in the page (emplacement, rule)", async () => {
  const fetch = mockApi({
    "/zones": zones,
    "/horloge": { maintenant: MAINTENANT },
    "/decisions": (url: URL) =>
      decisions.filter(
        (d) => !url.searchParams.get("statut") || d.statut === url.searchParams.get("statut"),
      ),
  });
  renderWithProviders(<Decisions />, { route: "/decisions?zone=z1" });
  await screen.findByText("HR > 90 % sur z1-B2");
  expect(appels(fetch, /\/decisions$/)[0].url.searchParams.get("zone")).toBe("z1");

  fireEvent.change(screen.getByRole("combobox", { name: "Statut" }), {
    target: { value: "proposee" },
  });
  await waitFor(() =>
    expect(screen.queryByText("humidité du substrat basse")).not.toBeInTheDocument(),
  );
  expect(
    appels(fetch, /\/decisions$/)
      .at(-1)!
      .url.searchParams.get("statut"),
  ).toBe("proposee");

  fireEvent.change(screen.getByRole("combobox", { name: "Période" }), {
    target: { value: "24 h" },
  });
  await waitFor(() =>
    expect(
      appels(fetch, /\/decisions$/)
        .at(-1)!
        .url.searchParams.get("debut"),
    ).toBe("2026-10-11T12:00:00.000Z"),
  );

  // Filtres appliqués dans la page, sans nouvelle requête.
  const avant = appels(fetch, /\/decisions$/).length;
  fireEvent.change(screen.getByPlaceholderText("emplacement"), { target: { value: "z1-A1" } });
  expect(await screen.findByText("Aucune décision pour ces filtres.")).toBeInTheDocument();
  fireEvent.change(screen.getByPlaceholderText("emplacement"), { target: { value: "z1-B2" } });
  expect(await screen.findByText("HR > 90 % sur z1-B2")).toBeInTheDocument();
  fireEvent.change(screen.getByPlaceholderText("règle"), { target: { value: "arrosage" } });
  expect(await screen.findByText("Aucune décision pour ces filtres.")).toBeInTheDocument();
  expect(appels(fetch, /\/decisions$/)).toHaveLength(avant);
});

test("an empty log, then an error of the API", async () => {
  mockApi({ "/zones": zones, "/horloge": { maintenant: MAINTENANT }, "/decisions": [] });
  const { unmount } = renderWithProviders(<Decisions />);
  expect(await screen.findByText("Aucune décision pour ces filtres.")).toBeInTheDocument();
  unmount();

  mockApi({
    "/zones": zones,
    "/horloge": { maintenant: MAINTENANT },
    "/decisions": () => json({ detail: "authentification requise" }, 401),
  });
  renderWithProviders(<Decisions />);
  expect(await screen.findByRole("alert")).toHaveTextContent("authentification requise");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});
