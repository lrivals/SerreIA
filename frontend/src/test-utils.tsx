import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";

export function renderWithProviders(
  ui: ReactElement,
  { client, route = "/" }: { client?: QueryClient; route?: string } = {},
) {
  const qc = client ?? new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter
        initialEntries={[route]}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        {ui}
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

export const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** Réponse d'une route de `mockApi` : un corps JSON (200), ou une fonction de l'URL et de la
 * requête qui rend un corps ou une `Response` (neuve à chaque appel : elle ne se lit qu'une fois). */
type Route = unknown | ((url: URL, init: RequestInit | undefined) => unknown);

/** Remplace `fetch` par une API simulée : `routes` associe un chemin sans `/api` ni
 * paramètres (`"/zones/z1/tableau"`), précédé ou non de la méthode (`"POST /zones"`), à sa
 * réponse. Un chemin inconnu rend 404. Rend le mock, pour inspecter les appels. */
export function mockApi(routes: Record<string, Route>) {
  const fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    const path = url.pathname.replace(/^\/api/, "");
    const method = init?.method ?? "GET";
    const key = `${method} ${path}` in routes ? `${method} ${path}` : path;
    if (!(key in routes)) return Promise.resolve(json({ detail: `${path} inconnu` }, 404));
    const route = routes[key];
    const body = typeof route === "function" ? route(url, init) : route;
    return Promise.resolve(body instanceof Response ? body : json(body));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

/** URL et requête du n-ième appel de `fetch` dont le chemin vérifie `pattern`. */
export function appels(fetch: ReturnType<typeof mockApi>, pattern: RegExp) {
  return fetch.mock.calls
    .map(([input, init]) => ({ url: new URL(String(input), window.location.origin), init }))
    .filter(({ url }) => pattern.test(url.pathname));
}
