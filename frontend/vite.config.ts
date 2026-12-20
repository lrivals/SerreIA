import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";
import { defineConfig } from "vitest/config";

// Development: `npm run dev` with `python -m backend.api` on :8000 (docs/12 §5).
const API = process.env.SERREIA_API ?? "http://127.0.0.1:8000";

// Vendor chunks, first match wins. Only the libraries themselves are listed: their own
// dependencies (d3-*, redux, ...) are placed by Rollup next to whoever uses them.
const VENDOR_CHUNKS: [string, RegExp][] = [
  ["react", /\/node_modules\/(react|react-dom|scheduler)\//],
  ["radix", /\/node_modules\/@radix-ui\//],
  ["recharts", /\/node_modules\/recharts\//],
  ["xyflow", /\/node_modules\/@xyflow\//],
  ["phaser", /\/node_modules\/phaser\//],
];

// Read-only PWA (docs/18 U6): web manifest and service worker `src/sw.ts` (injectManifest: the
// API cache has its own rules, `src/pwa/regles.ts`, tested by Vitest). Precache: the shell and
// the lazy pages, without Phaser, the `/jeu` page, its font and the sprites (cached when the
// game view is opened). New version on demand (registerType "prompt", `src/pwa/MiseAJour.tsx`).
// Service worker off with `npm run dev`, unless `SERREIA_PWA_DEV=1`.
const pwa = VitePWA({
  strategies: "injectManifest",
  srcDir: "src",
  filename: "sw.ts",
  registerType: "prompt",
  injectRegister: false, // registered by src/pwa/enregistrer.ts
  manifest: {
    name: "SerreIA — serre pilotée",
    short_name: "SerreIA",
    description: "Suivi de la serre : mesures, alertes, décisions, en lecture hors ligne.",
    lang: "fr",
    dir: "ltr",
    start_url: "/",
    scope: "/",
    display: "standalone",
    theme_color: "#006e30", // --primary of the light theme (oklch(0.47 0.13 150))
    background_color: "#f8faf7", // --background
    icons: [
      { src: "/icons/pwa-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/pwa-512.png", sizes: "512x512", type: "image/png" },
      {
        src: "/icons/pwa-maskable-512.png",
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
      { src: "/icons/icone.svg", sizes: "any", type: "image/svg+xml" },
    ],
  },
  injectManifest: {
    globPatterns: ["**/*.{js,css,html,svg,png,woff2}"],
    globIgnores: [
      "**/phaser-*.js",
      "**/SerreJeu-*.{js,css}",
      "**/press-start-*",
      "sprites/**",
      "icons/icone-maskable.svg",
    ],
  },
  devOptions: { enabled: process.env.SERREIA_PWA_DEV === "1", type: "module" },
});

export default defineConfig({
  plugins: [react(), tailwindcss(), pwa],
  resolve: { alias: { "@": path.resolve(__dirname, "src") } },
  server: {
    proxy: {
      "/api": { target: API, changeOrigin: true },
      "/ws": { target: API.replace(/^http/, "ws"), ws: true },
    },
  },
  build: {
    // Phaser (~1.2 MB, docs/13) is over this limit on purpose: it is fetched only on /jeu.
    chunkSizeWarningLimit: 500,
    rollupOptions: {
      output: {
        // Dependencies of these libraries are not dragged into their chunk (otherwise clsx or
        // d3-color, shared with the shell or React Flow, would make them load recharts).
        onlyExplicitManualChunks: true,
        // Stable vendor chunks (docs/18 U2): cached across releases, and recharts, React Flow
        // and Phaser stay out of the entry chunk. `npm run check-bundle` keeps it under 300 kB.
        manualChunks(id) {
          if (!id.includes("/node_modules/")) return undefined;
          return VENDOR_CHUNKS.find(([, pattern]) => pattern.test(id))?.[0];
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    // `npm run test:coverage` (docs/18 U4) : seuils juste sous la couverture mesurée, pour
    // qu’une baisse casse la CI (mesuré sans les démos de public/, absentes de la CI : 43,4 à 44,2 %
    // des lignes). Les remonter quand la couverture progresse.
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/**/*.test-utils.ts", "src/test-*", "src/**/*.d.ts"],
      reporter: ["text-summary", "html"],
      thresholds: { lines: 43, statements: 43, functions: 68, branches: 77 },
    },
  },
});
