import { act, screen } from "@testing-library/react";
import { reinitialiserPwa, signalerReponse } from "@/pwa/etat";
import { EN_TETE_CACHE } from "@/pwa/regles";
import { mockApi, renderWithProviders } from "@/test-utils";
import { Layout } from "./Layout";

afterEach(() => {
  act(reinitialiserPwa);
  vi.unstubAllGlobals();
});

describe("bandeau de Layout (U3, U6)", () => {
  it("signale des données lues dans le cache du service worker, puis le retour du réseau", () => {
    mockApi({ "/auth": { requise: false } });
    renderWithProviders(<Layout>page</Layout>);
    expect(screen.queryByText(/Données en cache/)).not.toBeInTheDocument();

    const date = new Date(Date.now() - 60_000).toUTCString();
    act(() => signalerReponse(new Response("{}", { headers: { [EN_TETE_CACHE]: date } })));
    expect(screen.getByRole("status")).toHaveTextContent(
      /Données en cache \(réponse de \d\d:\d\d\)/,
    );
    // Le temps réel n'est pas encore tenté : pas de message de reconnexion.
    expect(screen.queryByText(/reconnexion/)).not.toBeInTheDocument();

    act(() => signalerReponse(new Response("{}")));
    expect(screen.queryByText(/Données en cache/)).not.toBeInTheDocument();
  });
});
