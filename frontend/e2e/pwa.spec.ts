import { expect, test } from "@playwright/test";

// PWA en lecture (docs/18 U6) sur le front construit servi par l'API (127.0.0.1 : contexte
// sécurisé, le service worker s'enregistre) : manifest lié, service worker actif, puis hors
// ligne la coquille et les dernières réponses GET restent affichées, signalées par le bandeau.
test("PWA : manifest, service worker et lecture hors ligne", async ({ page, context }) => {
  await page.goto("/tableau?zone=z1");
  await expect(page.getByTestId("tuile").first()).toBeVisible();

  const href = await page.locator('link[rel="manifest"]').getAttribute("href");
  expect(href).toBe("/manifest.webmanifest");
  const manifest = await (await page.request.get(href!)).json();
  expect(manifest).toMatchObject({ short_name: "SerreIA", lang: "fr", display: "standalone" });

  // Service worker actif et maître de la page (clientsClaim), precache installé.
  await page.evaluate(() => navigator.serviceWorker.ready);
  await expect
    .poll(() => page.evaluate(() => navigator.serviceWorker.controller?.scriptURL ?? null))
    .toMatch(/\/sw\.js$/);
  // Une lecture passée par le service worker remplit le cache de l'API.
  await page.reload();
  await expect(page.getByTestId("tuile").first()).toBeVisible();
  await expect
    .poll(() => page.evaluate(async () => (await (await caches.open("serreia-api")).keys()).length))
    .toBeGreaterThan(0);

  await context.setOffline(true);
  await page.reload();
  await expect(page.getByTestId("tuile").first()).toBeVisible();
  await expect(page.getByText(/Données en cache \(réponse de/)).toBeVisible();
  await context.setOffline(false);
});
