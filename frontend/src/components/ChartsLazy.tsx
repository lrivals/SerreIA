// Lazy wrappers around the Recharts curves (./Charts): recharts (~350 kB) is fetched the
// first time a curve is drawn, not with the application shell (docs/18 U2). The fallback
// keeps the height of the curve so the layout does not jump.
import { type ComponentProps, lazy, Suspense } from "react";
import type * as Charts from "./Charts";

const MiniCourbeImpl = lazy(() => import("./Charts").then((m) => ({ default: m.MiniCourbe })));
const CourbeImpl = lazy(() => import("./Charts").then((m) => ({ default: m.Courbe })));

/** Dashboard sparkline (decorative, hidden from assistive technologies). */
export function MiniCourbe(props: ComponentProps<typeof Charts.MiniCourbe>) {
  return (
    <Suspense fallback={<div className="h-10" aria-hidden />}>
      <MiniCourbeImpl {...props} />
    </Suspense>
  );
}

/** Time series of the decision record. */
export function Courbe(props: ComponentProps<typeof Charts.Courbe>) {
  return (
    <Suspense
      fallback={
        <div
          role="status"
          aria-live="polite"
          className="flex items-center justify-center text-xs text-muted-foreground"
          style={{ height: props.height ?? 160 }}
        >
          Chargement du graphique…
        </div>
      }
    >
      <CourbeImpl {...props} />
    </Suspense>
  );
}
