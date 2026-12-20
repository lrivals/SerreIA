// Drag and drop in jsdom (docs/18 U5): jsdom lays nothing out, every rectangle is empty. `placer`
// gives the elements found by `data-testid` a rectangle (the dnd-kit overlay, positioned in
// `fixed`, keeps the one of its inline style), then `glisserClavier` and `glisserPointeur` play
// the gestures that @dnd-kit listens to.
import { act, fireEvent } from "@testing-library/react";

type Rect = [left: number, top: number, width: number, height: number];

// jsdom has no PointerEvent: without it, `fireEvent.pointerDown` loses `isPrimary` and
// `pointerType`, which the pointer sensor reads.
if (typeof window.PointerEvent === "undefined") {
  class PointerEventJsdom extends MouseEvent {
    pointerId: number;
    pointerType: string;
    isPrimary: boolean;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
      this.pointerType = init.pointerType ?? "";
      this.isPrimary = init.isPrimary ?? false;
    }
  }
  window.PointerEvent = PointerEventJsdom as unknown as typeof PointerEvent;
}

const rectangle = ([left, top, width, height]: Rect) =>
  ({
    left,
    top,
    width,
    height,
    x: left,
    y: top,
    right: left + width,
    bottom: top + height,
    toJSON: () => ({}),
  }) as DOMRect;

export function placer(rects: Record<string, Rect>) {
  return vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (
    this: HTMLElement,
  ) {
    const r = this.dataset.testid ? rects[this.dataset.testid] : undefined;
    if (r) return rectangle(r);
    const s = this.style;
    if (s.position === "fixed")
      return rectangle([
        parseFloat(s.left) || 0,
        parseFloat(s.top) || 0,
        parseFloat(s.width) || 0,
        parseFloat(s.height) || 0,
      ]);
    return rectangle([0, 0, 0, 0]);
  });
}

/** The keyboard sensor listens to the document from the next tick of the event loop. */
const tick = () => act(() => new Promise((r) => setTimeout(r, 0)));

/** Space on `source`, then the arrow keys, then Space (or Escape to cancel). */
export async function glisserClavier(source: HTMLElement, fleches: string[], fin = "Space") {
  source.focus();
  fireEvent.keyDown(source, { code: "Space", key: " " });
  await tick();
  for (const code of fleches) {
    fireEvent.keyDown(document, { code, key: code });
    await tick();
  }
  fireEvent.keyDown(document, { code: fin, key: fin === "Space" ? " " : fin });
  await tick();
}

const attendre = (ms: number) => act(() => new Promise((r) => setTimeout(r, ms)));

/** Finger on `source` at (x, y), held `appui` ms, moved by steps to (x2, y2), lifted. The touch
 * sensor listens to the touched element itself. */
export async function glisserDoigt(
  source: HTMLElement,
  [x, y]: [number, number],
  [x2, y2]: [number, number],
  appui = 300,
) {
  const doigt = (clientX: number, clientY: number) => [{ clientX, clientY, identifier: 1 }];
  fireEvent.touchStart(source, { touches: doigt(x, y), changedTouches: doigt(x, y) });
  await attendre(appui);
  for (let i = 1; i <= 4; i++) {
    const p = doigt(x + ((x2 - x) * i) / 4, y + ((y2 - y) * i) / 4);
    fireEvent.touchMove(source, { touches: p, changedTouches: p });
  }
  await tick();
  fireEvent.touchEnd(source, { touches: [], changedTouches: doigt(x2, y2) });
  await tick();
}

/** Press on `source` at (x, y), move by steps to (x2, y2), release. */
export async function glisserPointeur(
  source: HTMLElement,
  [x, y]: [number, number],
  [x2, y2]: [number, number],
  pointerType = "mouse",
) {
  const init = { isPrimary: true, button: 0, pointerType, pointerId: 1 };
  fireEvent.pointerDown(source, { ...init, clientX: x, clientY: y });
  for (let i = 1; i <= 4; i++)
    fireEvent.pointerMove(document, {
      ...init,
      clientX: x + ((x2 - x) * i) / 4,
      clientY: y + ((y2 - y) * i) / 4,
    });
  await tick();
  fireEvent.pointerUp(document, { ...init, clientX: x2, clientY: y2 });
  await tick();
}
