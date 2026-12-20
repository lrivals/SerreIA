import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { Recette, Zone, ZonePlan } from "@/api/types";
import { mockApi } from "@/test-utils";
import { useConstructeur } from "./useConstructeur";

const zone = { id: "z1", nom: "Tomates" } as Zone;
const plan = {
  zone,
  emplacements: [{ id: "z1-A1", code: "A1" }],
  cameras: [],
} as unknown as ZonePlan;
const recettes = [
  { id: "tomate-standard", espece: "tomate", stades: {} },
  { id: "tomate-cerise", espece: "tomate", stades: {} },
  { id: "basilic-standard", espece: "basilic", stades: {} },
] as Recette[];

function rendre(route: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter
        initialEntries={[route]}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        {children}
      </MemoryRouter>
    </QueryClientProvider>
  );
  return renderHook(() => ({ c: useConstructeur(), location: useLocation() }), { wrapper });
}

beforeEach(() =>
  mockApi({ "/zones": [zone], "/zones/z1/plan": plan, "/cameras": [], "/recettes": recettes }),
);
afterEach(() => vi.unstubAllGlobals());

describe("useConstructeur", () => {
  it("plan of the zone, sorted species without duplicates, selection in the URL", async () => {
    const { result } = rendre("/constructeur?zone=z1");
    await waitFor(() => expect(result.current.c.plan).toBeDefined());
    expect(result.current.c.zone).toBe("z1");
    await waitFor(() => expect(result.current.c.especes).toEqual(["basilic", "tomate"]));
    expect(result.current.c.current).toBeUndefined();

    act(() => result.current.c.select("z1-A1"));
    expect(result.current.location.search).toBe("?zone=z1&emplacement=z1-A1");
    expect(result.current.c.current?.code).toBe("A1");
    act(() => result.current.c.select(null));
    expect(result.current.location.search).toBe("?zone=z1");

    act(() => result.current.c.choisirZone(undefined));
    expect(result.current.location.search).toBe("");
  });

  it("opens the region editor of the camera named in the URL", () => {
    const { result } = rendre("/constructeur?zone=z1&regions=cam-01");
    expect(result.current.c.pending).toEqual({ kind: "regions", camera: "cam-01" });
    act(() => result.current.c.setPending({ kind: "zone" }));
    expect(result.current.c.pending).toEqual({ kind: "zone" });
  });
});
