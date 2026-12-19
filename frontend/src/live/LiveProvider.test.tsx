import { act, screen } from "@testing-library/react";
import { setToken } from "@/api/client";
import { SimBanner } from "@/components/SimBanner";
import { renderWithProviders } from "@/test-utils";
import { LiveProvider, useLive } from "./LiveProvider";
import { UNAUTHORIZED } from "./reconnect";

class FakeSocket {
  static all: FakeSocket[] = [];
  static OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  constructor(public url: string) {
    FakeSocket.all.push(this);
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  message(data: unknown) {
    this.onmessage?.({ data });
  }
  drop(code = 1006) {
    this.readyState = 3;
    this.onclose?.({ code });
  }
  close() {
    this.drop(1000);
  }
}

function Probe() {
  const { connected, received, reconnect, unauthorized } = useLive();
  return (
    <p>
      {connected ? "connecté" : "déconnecté"} {received} essai={reconnect?.attempt ?? 0}{" "}
      {unauthorized ? "refusé" : ""}
    </p>
  );
}

beforeEach(() => {
  FakeSocket.all = [];
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.spyOn(Math, "random").mockReturnValue(1);
  vi.spyOn(console, "warn").mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

const last = () => FakeSocket.all[FakeSocket.all.length - 1];

test("bad messages are ignored and the reconnection backs off", () => {
  renderWithProviders(
    <LiveProvider>
      <Probe />
    </LiveProvider>,
  );
  act(() => last().open());
  act(() => {
    last().message("{pas du json");
    last().message('{"kind":"capteur","zone":"z1","subject":"temperature","payload":{}}');
  });
  expect(screen.getByText(/connecté 1 essai=0/)).toBeInTheDocument();
  act(() => last().drop());
  expect(screen.getByText(/déconnecté 1 essai=1/)).toBeInTheDocument();
  act(() => vi.advanceTimersByTime(999));
  expect(FakeSocket.all).toHaveLength(1);
  act(() => vi.advanceTimersByTime(1));
  expect(FakeSocket.all).toHaveLength(2);
  act(() => last().drop());
  act(() => vi.advanceTimersByTime(1999));
  expect(FakeSocket.all).toHaveLength(2); // second attempt after 2 s
  act(() => vi.advanceTimersByTime(1));
  act(() => last().open());
  expect(screen.getByText(/connecté 1 essai=0/)).toBeInTheDocument();
});

test("the token goes to the WebSocket, a refusal asks for a login", () => {
  setToken("t.sig");
  const login = vi.fn();
  window.addEventListener("serreia:login", login);
  renderWithProviders(
    <LiveProvider>
      <Probe />
    </LiveProvider>,
  );
  expect(last().url).toMatch(/\/ws\/live\?jeton=t\.sig$/);
  act(() => last().drop(UNAUTHORIZED));
  expect(login).toHaveBeenCalledOnce();
  expect(screen.getByText(/refusé/)).toBeInTheDocument();
  act(() => vi.advanceTimersByTime(60_000));
  expect(FakeSocket.all).toHaveLength(1); // no retry until the login
  act(() => setToken("u.sig"));
  expect(FakeSocket.all).toHaveLength(2);
  expect(last().url).toMatch(/jeton=u\.sig$/);
  window.removeEventListener("serreia:login", login);
});

test("a dead simulation shows a banner until a connection without it", () => {
  renderWithProviders(
    <LiveProvider>
      <SimBanner />
    </LiveProvider>,
  );
  act(() => last().open());
  expect(screen.queryByRole("alert")).toBeNull();
  act(() =>
    last().message(
      '{"kind":"sim_arrete","zone":null,"subject":null,"payload":{"erreur":"RuntimeError: modèle divergent"}}',
    ),
  );
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Simulation arrêtée : RuntimeError: modèle divergent",
  );
  act(() => last().message('{"kind":"capteur","zone":"z1","subject":"temperature","payload":{}}'));
  expect(screen.getByRole("alert")).toBeInTheDocument(); // other events do not clear it
  act(() => last().drop());
  expect(screen.getByRole("alert")).toBeInTheDocument(); // still dead while offline
  act(() => vi.advanceTimersByTime(1000));
  act(() => last().open()); // the API restarted: no `sim_arrete` on this connection
  expect(screen.queryByRole("alert")).toBeNull();
});
