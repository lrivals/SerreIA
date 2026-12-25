import { expect, test } from "@playwright/test";
import { verifierAccessibilite } from "./axe";

// Notifications des alertes critiques (docs/18 U6) : le réglage de l'écran Système, puis un
// message poussé au service worker par le protocole DevTools (aucun service de notification
// réel) : la notification affichée porte le titre, le texte et l'étiquette de l'alerte. Le
// Chromium complet en mode headless : la coquille headless refuse toute notification.
test.use({ channel: "chromium" });

test("PWA : notification d'une alerte critique", async ({ page, context }) => {
  await context.grantPermissions(["notifications"]);
  await page.goto("/systeme");
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect(page.getByText("Notifications des alertes critiques")).toBeVisible();
  await expect(page.getByText("désactivées", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Activer" })).toBeVisible();
  await verifierAccessibilite(page, "le réglage des notifications");

  const cdp = await context.newCDPSession(page);
  const enregistrement = new Promise<string>((resolve) =>
    cdp.on("ServiceWorker.workerRegistrationUpdated", ({ registrations }) => {
      const r = registrations.find((x) => !x.isDeleted);
      if (r) resolve(r.registrationId);
    }),
  );
  await cdp.send("ServiceWorker.enable");
  const registrationId = await enregistrement;
  const alerte = {
    titre: "Alerte critique, zone z1",
    corps: "z1 : gel, chauffage en panne",
    zone: "z1",
    url: "/tableau?zone=z1",
    tag: "alerte-e2e",
  };
  await cdp.send("ServiceWorker.deliverPushMessage", {
    origin: new URL(page.url()).origin,
    registrationId,
    data: JSON.stringify(alerte),
  });
  await expect
    .poll(() =>
      page.evaluate(async () => {
        const reg = await navigator.serviceWorker.ready;
        return (await reg.getNotifications()).map((n) => [n.title, n.body, n.tag, n.data?.url]);
      }),
    )
    .toEqual([[alerte.titre, alerte.corps, alerte.tag, alerte.url]]);
});
