import { NavLink } from "react-router-dom";
import { useLive } from "@/live/LiveProvider";

/** Banner of a dead integrated simulation (`sim_arrete`, docs/18 A7): the greenhouse shown
 * no longer moves until the API restarts. */
export function SimBanner() {
  const { simArrete } = useLive();
  if (!simArrete) return null;
  return (
    <div
      role="alert"
      className="flex items-center gap-3 border-b border-bad/50 bg-bad/10 px-4 py-1.5 text-xs"
    >
      <span>
        Simulation arrêtée{simArrete.erreur ? ` : ${simArrete.erreur}` : ""}. Les données ne bougent
        plus, relancer l'API.
      </span>
      <NavLink to="/systeme" className="underline">
        Système
      </NavLink>
    </div>
  );
}
