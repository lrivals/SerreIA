import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Loading } from "./components/common";
import { Layout } from "./components/Layout";
import { LiveProvider } from "./live/LiveProvider";

// Every page is its own chunk (docs/18 U2): the entry chunk keeps the shell (layout, router,
// query client, live feed); recharts only comes with the curves, React Flow with /arbre,
// Phaser with /jeu.
const Dashboard = lazy(() => import("./pages/Dashboard").then((m) => ({ default: m.Dashboard })));
const Consommation = lazy(() =>
  import("./pages/Consommation").then((m) => ({ default: m.Consommation })),
);
const Constructeur = lazy(() =>
  import("./pages/Constructeur").then((m) => ({ default: m.Constructeur })),
);
const Equipements = lazy(() =>
  import("./pages/Equipements").then((m) => ({ default: m.Equipements })),
);
const Decisions = lazy(() => import("./pages/Decisions").then((m) => ({ default: m.Decisions })));
const FicheDecisionPage = lazy(() =>
  import("./pages/FicheDecisionPage").then((m) => ({ default: m.FicheDecisionPage })),
);
const Agent = lazy(() => import("./pages/Agent").then((m) => ({ default: m.Agent })));
const Regles = lazy(() => import("./pages/Regles").then((m) => ({ default: m.Regles })));
const Systeme = lazy(() => import("./pages/Systeme").then((m) => ({ default: m.Systeme })));
const Arbre = lazy(() => import("./pages/Arbre")); // React Flow: loaded on demand
const SerreJeu = lazy(() => import("./game/SerreJeu")); // Phaser and the sprites: loaded on demand
const Impression = lazy(() => import("./pages/Impression")); // printed-parts configurator (docs/21)

export function App() {
  return (
    <LiveProvider>
      <Layout>
        <Suspense fallback={<Loading label="Chargement de la page…" />}>
          <Routes>
            <Route path="/" element={<Navigate to="/tableau" replace />} />
            <Route path="/tableau" element={<Dashboard />} />
            <Route path="/constructeur" element={<Constructeur />} />
            <Route path="/equipements" element={<Equipements />} />
            <Route path="/consommation" element={<Consommation />} />
            <Route path="/decisions" element={<Decisions />} />
            <Route path="/decisions/:id" element={<FicheDecisionPage />} />
            <Route path="/arbre" element={<Arbre />} />
            <Route path="/agent" element={<Agent />} />
            <Route path="/jeu" element={<SerreJeu />} />
            <Route path="/impression" element={<Impression />} />
            <Route path="/regles" element={<Regles />} />
            <Route path="/systeme" element={<Systeme />} />
            <Route path="*" element={<Navigate to="/tableau" replace />} />
          </Routes>
        </Suspense>
      </Layout>
    </LiveProvider>
  );
}
