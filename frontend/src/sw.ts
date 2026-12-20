/// <reference lib="webworker" />
// Service worker of the read-only PWA (docs/18 U6), built by vite-plugin-pwa (injectManifest).
// - shell precached (`self.__WB_MANIFEST`: index.html, entry, lazy pages, CSS, icons), except
//   Phaser and the `/jeu` page, cached when first used;
// - navigations served by index.html outside the API, the WebSocket and the documentation;
// - GET `/api/…` NetworkFirst: the network answers, the last stored answer otherwise (marked
//   `X-SerreIA-Cache`); only 200 JSON answers are stored, never the session nor the captures.
// No push notification: Web Push needs VAPID keys and a server side (limit of U6).
import { clientsClaim } from "workbox-core";
import { ExpirationPlugin } from "workbox-expiration";
import {
  cleanupOutdatedCaches,
  createHandlerBoundToURL,
  precacheAndRoute,
} from "workbox-precaching";
import { NavigationRoute, registerRoute } from "workbox-routing";
import { CacheFirst, NetworkFirst, StaleWhileRevalidate } from "workbox-strategies";
import {
  API_MAX_AGE_S,
  API_MAX_ENTREES,
  apiEnCache,
  CACHE_API,
  DELAI_RESEAU_S,
  marquerCache,
  NAVIGATION_EXCLUE,
  reponseACacher,
} from "./pwa/regles";

declare let self: ServiceWorkerGlobalScope;

// Update on demand (registerType "prompt"): the page sends SKIP_WAITING when the user accepts.
self.addEventListener("message", (event) => {
  if (event.data?.type === "SKIP_WAITING") void self.skipWaiting();
});
clientsClaim();

precacheAndRoute(self.__WB_MANIFEST);
cleanupOutdatedCaches();

registerRoute(
  new NavigationRoute(createHandlerBoundToURL("index.html"), { denylist: NAVIGATION_EXCLUE }),
);

registerRoute(
  ({ request, url }) => apiEnCache(url, request.method, self.location.origin),
  new NetworkFirst({
    cacheName: CACHE_API,
    networkTimeoutSeconds: DELAI_RESEAU_S,
    plugins: [
      {
        cacheWillUpdate: async ({ response }) => (reponseACacher(response) ? response : null),
        cachedResponseWillBeUsed: async ({ cachedResponse }) =>
          cachedResponse ? marquerCache(cachedResponse) : null,
      },
      new ExpirationPlugin({
        maxEntries: API_MAX_ENTREES,
        maxAgeSeconds: API_MAX_AGE_S,
        purgeOnQuotaError: true,
      }),
    ],
  }),
);

// Hashed files left out of the precache (Phaser, the `/jeu` page, its font): immutable.
registerRoute(
  ({ url, request }) =>
    url.origin === self.location.origin &&
    request.method === "GET" &&
    url.pathname.startsWith("/assets/"),
  new CacheFirst({
    cacheName: "serreia-assets",
    plugins: [new ExpirationPlugin({ maxEntries: 40, purgeOnQuotaError: true })],
  }),
);

// Sprite atlas of the game view (not hashed): served from the cache, refreshed behind.
registerRoute(
  ({ url }) => url.origin === self.location.origin && url.pathname.startsWith("/sprites/"),
  new StaleWhileRevalidate({
    cacheName: "serreia-sprites",
    plugins: [new ExpirationPlugin({ maxEntries: 60, purgeOnQuotaError: true })],
  }),
);
