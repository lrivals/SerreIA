import { BACKOFF, backoffDelay, liveUrl, parseJsonObject } from "./reconnect";

test("the backoff doubles, is capped and jittered", () => {
  const min = () => 0;
  const max = () => 1;
  expect([1, 2, 3, 4].map((n) => backoffDelay(n, max))).toEqual([1000, 2000, 4000, 8000]);
  expect([1, 2, 3].map((n) => backoffDelay(n, min))).toEqual([500, 1000, 2000]);
  expect(backoffDelay(20, max)).toBe(BACKOFF.maxMs);
  expect(backoffDelay(1000, max)).toBe(BACKOFF.maxMs); // no overflow
  for (let n = 1; n < 12; n++) {
    const d = backoffDelay(n);
    const ceiling = Math.min(BACKOFF.maxMs, BACKOFF.baseMs * 2 ** (n - 1));
    expect(d).toBeGreaterThanOrEqual(ceiling / 2);
    expect(d).toBeLessThanOrEqual(ceiling);
  }
});

test("unreadable messages are dropped, not thrown", () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  expect(parseJsonObject('{"kind":"capteur","zone":"z1"}')).toEqual({
    kind: "capteur",
    zone: "z1",
  });
  for (const bad of ["{not json", "", "42", "null", "[1,2]", new ArrayBuffer(2)])
    expect(parseJsonObject(bad)).toBeNull();
  expect(warn).toHaveBeenCalled();
  warn.mockRestore();
});

test("the token goes in the WebSocket URL", () => {
  expect(liveUrl({ protocol: "http:", host: "pi.local:8000" }, null)).toBe(
    "ws://pi.local:8000/ws/live",
  );
  expect(liveUrl({ protocol: "https:", host: "serre" }, "a.b+c")).toBe(
    "wss://serre/ws/live?jeton=a.b%2Bc",
  );
});
