import { act, renderHook } from "@testing-library/react";
import { heureLocale, useHorloge } from "./useHorloge";

describe("heureLocale", () => {
  it("hour and label in the time zone of the greenhouse", () => {
    // 13:45 UTC in October: 15:45 in Paris (summer time)
    expect(heureLocale(Date.parse("2026-10-16T13:45:00Z"), "Europe/Paris")).toEqual({
      heure: 15.75,
      libelle: "15:45",
    });
    expect(heureLocale(Date.parse("2026-10-16T13:45:00Z"), "UTC").libelle).toBe("13:45");
  });

  it("falls back on the local time with an unknown time zone", () => {
    const ts = Date.parse("2026-10-16T13:45:00Z");
    const d = new Date(ts);
    expect(heureLocale(ts, "Pas/Un_Fuseau")).toEqual({
      heure: d.getHours() + d.getMinutes() / 60,
      libelle: d.toTimeString().slice(0, 5),
    });
  });
});

describe("useHorloge", () => {
  afterEach(() => vi.useRealTimers());

  it("follows the clock every 30 s, or the replay instant", () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    vi.setSystemTime(new Date("2026-10-16T13:45:00Z"));
    const { result, rerender } = renderHook(
      ({ actif }) =>
        useHorloge("UTC", {
          actif,
          t: Date.parse("2026-10-16T02:15:00Z"),
          chrono: actif ? ({} as never) : null,
        }),
      { initialProps: { actif: false } },
    );
    expect(result.current.libelle).toBe("13:45");
    act(() => vi.advanceTimersByTime(60_000));
    expect(result.current.libelle).toBe("13:46");

    rerender({ actif: true });
    expect(result.current).toEqual({ heure: 2.25, libelle: "02:15" });
  });
});
