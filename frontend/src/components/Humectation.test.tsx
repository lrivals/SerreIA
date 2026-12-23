import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { CalibrationHumectation, Humectation as Observation } from "@/api/types";
import { appels, json, mockApi, renderWithProviders } from "@/test-utils";
import { Humectation } from "./Humectation";

const observation: Observation = {
  id: 7,
  zone: "z1",
  etat: "mouillee",
  ts: "2026-10-15T04:00:00+00:00",
  notes: null,
  saisie: "2026-10-15T04:00:00+00:00",
  source: "utilisateur",
  conversation_id: null,
};

const calibration = (c: Partial<CalibrationHumectation> = {}): CalibrationHumectation => ({
  zone: "z1",
  actuel: 90,
  episodes: 3,
  episodes_utilisables: 2,
  episodes_min: 5,
  seuils: [],
  recommande: null,
  erreur_mediane_h: null,
  fiable: false,
  liste: [],
  ...c,
});

const routes = (extra: Record<string, unknown> = {}) =>
  mockApi({
    "/humectation": [observation],
    "/humectation/calibration": calibration(),
    ...extra,
  });

describe("Humectation", () => {
  it("records what was seen, on the clock of the server", async () => {
    const fetch = routes({ "POST /humectation": () => json(observation, 201) });
    renderWithProviders(<Humectation zone="z1" />);
    fireEvent.change(await screen.findByLabelText("Vu"), { target: { value: "30" } });
    fireEvent.click(screen.getByRole("button", { name: "Feuilles sèches" }));
    await waitFor(() => {
      const post = appels(fetch, /humectation$/).find((a) => a.init?.method === "POST");
      expect(JSON.parse(String(post?.init?.body))).toEqual({
        zone: "z1",
        etat: "seche",
        il_y_a_min: 30,
      });
    });
    await waitFor(() => expect(screen.getByLabelText("Vu")).toHaveValue("0"));
  });

  it("says how many spells are missing, without a threshold to apply", async () => {
    routes();
    renderWithProviders(<Humectation zone="z1" />);
    expect(await screen.findByText(/Encore 3 épisodes/)).toHaveTextContent("1 sans mesure");
    expect(screen.queryByRole("button", { name: "Appliquer" })).not.toBeInTheDocument();
  });

  it("applies the proposed threshold and reminds of the publication", async () => {
    const pret = calibration({ episodes_utilisables: 6, recommande: 85, erreur_mediane_h: 0.4 });
    const fetch = routes({
      "/humectation/calibration": pret,
      "POST /humectation/appliquer": { ...pret, actuel: 85 },
    });
    renderWithProviders(<Humectation zone="z1" />);
    expect(await screen.findByText(/à confirmer/)).toHaveTextContent("85 %");
    fireEvent.click(screen.getByRole("button", { name: "Appliquer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("prochaine publication");
    const [{ init }] = appels(fetch, /appliquer$/);
    expect(JSON.parse(String(init?.body))).toEqual({ zone: "z1" });
  });

  it("tells which observations the agent noted", async () => {
    routes({
      "/humectation": [
        { ...observation, id: 8, etat: "seche", source: "agent", conversation_id: "conv-1" },
        observation,
      ],
    });
    renderWithProviders(<Humectation zone="z1" />);
    const items = await screen.findAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Feuilles sèches");
    expect(items[0]).toHaveTextContent("noté par l’agent");
    expect(items[1]).not.toHaveTextContent("agent");
  });

  it("deletes an observation", async () => {
    const fetch = routes({ "DELETE /humectation/7": () => new Response(null, { status: 204 }) });
    renderWithProviders(<Humectation zone="z1" />);
    fireEvent.click(await screen.findByRole("button", { name: /Supprimer l’observation/ }));
    await waitFor(() => expect(appels(fetch, /humectation\/7$/)).toHaveLength(1));
  });
});
