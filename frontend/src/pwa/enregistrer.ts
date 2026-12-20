// Registration of the service worker (docs/18 U6), loaded after the first render. In
// development vite-plugin-pwa gives a module that registers nothing, unless
// `SERREIA_PWA_DEV=1` (vite.config.ts).
import { registerSW } from "virtual:pwa-register";
import { proposerMiseAJour } from "./etat";

export function enregistrerSw() {
  const mettreAJour = registerSW({
    // registerType "prompt": the new version waits until the user accepts it.
    onNeedRefresh: () => proposerMiseAJour(() => void mettreAJour(true)),
    onRegisterError: (e) => console.warn("service worker non enregistré", e),
  });
}
