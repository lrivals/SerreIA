import { renderHook } from "@testing-library/react";
import { donneesDemo } from "./fixture.test-utils";
import {
  fusionnerDonnees,
  rejouerTableau,
  useDonneesJeu,
  type RejeuDonnees,
} from "./useDonneesJeu";

const direct: RejeuDonnees = { actifs: null, valeur: () => null, etat: { actif: false, t: 0 } };

const rejeuA = (t: number, actifs: string[], valeurs: Record<string, number> = {}) =>
  ({
    actifs: new Set(actifs),
    valeur: (zone: string, type: string) => valeurs[`${zone}:${type}`] ?? null,
    etat: { actif: true, t },
  }) satisfies RejeuDonnees;

describe("fusionnerDonnees", () => {
  it("live: newer actuator states and node status replace the read ones", () => {
    const d = donneesDemo();
    const f = fusionnerDonnees(
      d,
      direct,
      {
        "z1:ventilo": { action: "on", valeur: null, ts: "2026-10-16T14:00:00Z" },
        "z1:led": { action: "off", valeur: null, ts: "2026-10-16T13:00:00Z" }, // older: ignored
      },
      { "esp32-z2": "offline" },
    );
    expect(f.actionneurs.find((a) => a.id === "ventilo-z1")?.etat?.action).toBe("on");
    expect(f.actionneurs.find((a) => a.id === "led-z1")?.etat?.action).toBe("on");
    expect(f.noeuds.find((n) => n.id === "esp32-z2")?.status).toBe("offline");
    expect(f.noeuds.find((n) => n.id === "esp32-z1")?.status).toBe("online");
    expect(f.tableaux).toBe(d.tableaux); // no replay: dashboards untouched
    expect(d.actionneurs.find((a) => a.id === "ventilo-z1")?.etat?.action).toBe("off");
  });

  it("replay: actuators on at that instant, air values of the series", () => {
    const t = Date.parse("2026-10-16T03:00:00Z");
    const f = fusionnerDonnees(
      donneesDemo(),
      rejeuA(t, ["z1:chauffage"], { "z1:temperature": 18, "z1:humidite": 60 }),
      { "z1:ventilo": { action: "on", valeur: null, ts: "2026-10-16T14:00:00Z" } },
      {},
    );
    const etat = (id: string) => f.actionneurs.find((a) => a.id === id)?.etat;
    expect(etat("chauffage-z1")).toEqual({
      ts: new Date(t).toISOString(),
      action: "on",
      valeur: null,
    });
    expect(etat("ventilo-z1")?.action).toBe("off"); // the live state does not apply in replay
    const tuile = (type: string) => f.tableaux.z1?.mesures.find((m) => m.type === type);
    expect(tuile("temperature")).toMatchObject({ valeur: 18, statut: "attention" });
    expect(tuile("humidite")).toMatchObject({ valeur: 60, statut: "ok" });
    expect(tuile("humidite_sol")?.valeur).toBe(38); // probe of an emplacement: not replayed
  });
});

describe("rejouerTableau", () => {
  it("keeps the tile without a value, and has no status without a range", () => {
    const t = donneesDemo().tableaux.z1!;
    const sansPlage = { ...t, mesures: t.mesures.map((m) => ({ ...m, plage: null })) };
    const r = rejouerTableau(sansPlage, (type) => (type === "humidite" ? 50 : null));
    expect(r.mesures.find((m) => m.type === "humidite")).toMatchObject({
      valeur: 50,
      statut: "inconnu",
    });
    expect(r.mesures.find((m) => m.type === "temperature")?.valeur).toBe(23.4);
  });
});

describe("useDonneesJeu", () => {
  it("is null without data, and computed again only when the replay changes step", () => {
    expect(renderHook(() => useDonneesJeu(null, direct, {}, {})).result.current).toBeNull();

    const d = donneesDemo();
    const t0 = Date.parse("2026-10-16T03:00:00Z");
    const [etats, noeuds] = [{}, {}];
    const { result, rerender } = renderHook(
      ({ t }) => useDonneesJeu(d, rejeuA(t, []), etats, noeuds),
      { initialProps: { t: t0 } },
    );
    const premier = result.current;
    rerender({ t: t0 + 60_000 }); // same 15 min step: same object
    expect(result.current).toBe(premier);
    rerender({ t: t0 + 900_000 }); // next step
    expect(result.current).not.toBe(premier);
  });
});
