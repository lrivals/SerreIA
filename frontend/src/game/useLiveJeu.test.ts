import { act, renderHook } from "@testing-library/react";
import type { LiveEvent } from "@/live/LiveProvider";
import { creerBus } from "./bus";
import { donneesDemo } from "./fixture.test-utils";
import { FileTaches } from "./tasks/fileTaches";
import { useLiveJeu } from "./useLiveJeu";

// The live feed of the provider, driven by the test.
const flux = vi.hoisted(() => ({
  abonnes: new Set<(e: unknown) => void>(),
  envoyer(e: unknown) {
    for (const fn of this.abonnes) fn(e);
  },
}));
vi.mock("@/live/LiveProvider", () => ({
  useLive: () => ({
    connected: true,
    subscribe: (fn: (e: unknown) => void) => {
      flux.abonnes.add(fn);
      return () => void flux.abonnes.delete(fn);
    },
  }),
}));

const etat = (subject: string, action: string): LiveEvent => ({
  kind: "etat",
  zone: "z1",
  subject,
  payload: { action, valeur: null, ts: "2026-10-16T14:00:00Z" },
});

function monter(props: Partial<Parameters<typeof useLiveJeu>[0]> = {}) {
  const bus = creerBus();
  const file = new FileTaches();
  const emis = vi.fn();
  bus.on("live:evenement", emis);
  const hook = renderHook((p: Partial<Parameters<typeof useLiveJeu>[0]>) =>
    useLiveJeu({ bus, file, donnees: donneesDemo(), ecoute: true, ...props, ...p }),
  );
  return { ...hook, bus, file, emis };
}

afterEach(() => {
  flux.abonnes.clear();
  vi.useRealTimers();
});

describe("useLiveJeu", () => {
  it("live events: actuator states, node status, the scene and the gardener's tasks", () => {
    const { result, file, emis } = monter();
    expect(result.current.connecte).toBe(true);
    expect(flux.abonnes.size).toBe(1);

    act(() => flux.envoyer(etat("ventilo", "on")));
    act(() => flux.envoyer({ kind: "status", subject: "esp32-z2", payload: "offline" }));
    expect(result.current.etatsLive["z1:ventilo"]).toEqual({
      action: "on",
      valeur: null,
      ts: "2026-10-16T14:00:00Z",
    });
    expect(result.current.noeudsLive).toEqual({ "esp32-z2": "offline" });
    expect(emis).toHaveBeenCalledTimes(2);
    expect(emis.mock.calls[0][0].evenement).toEqual(etat("ventilo", "on"));
    expect(file.taille).toBeGreaterThan(0); // the gardener goes to switch the fan on
  });

  it("does not listen to the feed in replay, but receives the replayed events", () => {
    const { result, rerender } = monter({ ecoute: false });
    expect(flux.abonnes.size).toBe(0);
    act(() => result.current.recevoir(etat("led", "off"), Date.parse("2026-10-16T03:00:00Z")));
    expect(result.current.etatsLive["z1:led"].action).toBe("off");

    rerender({ ecoute: true });
    expect(flux.abonnes.size).toBe(1);
  });

  it("demonstration: plays its events in a loop, from a blank state each time", () => {
    vi.useFakeTimers();
    const demo = [{ t: 2, evenement: etat("ventilo", "on") }];
    const { result } = monter({ demo, ecoute: false });
    expect(result.current.etatsLive).toEqual({});
    act(() => vi.advanceTimersByTime(2_000));
    expect(result.current.etatsLive["z1:ventilo"].action).toBe("on");
    act(() => vi.advanceTimersByTime(20_000)); // end of the cycle (last event + 20 s)
    expect(result.current.etatsLive).toEqual({});
    act(() => vi.advanceTimersByTime(2_000));
    expect(result.current.etatsLive["z1:ventilo"].action).toBe("on");
  });

  it("drops the 'to validate' tasks of decisions no longer proposed", () => {
    const donnees = donneesDemo();
    const { file, rerender } = monter({ donnees });
    const explication = donnees.propositions[0].explication;
    file.ajouter({
      cle: "noter-1",
      priorite: 2,
      action: "noter",
      zone: "z1",
      cible: null,
      bulle: null,
      texte: `à valider : ${explication}`,
      cree: Date.now(),
      compteur: 1,
      persistante: true,
    });
    expect(file.taille).toBe(1);
    rerender({ donnees: { ...donnees, propositions: [] } });
    expect(file.taille).toBe(0);
  });
});
