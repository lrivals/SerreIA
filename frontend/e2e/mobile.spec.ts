import { expect, test, type Page } from "@playwright/test";
import { verifierAccessibilite } from "./axe";

// Consultation et validation depuis le téléphone, dans la serre (docs/18 U5) : à 360 px de large,
// au doigt, aucune page ne défile horizontalement, le menu passe en tiroir et les boutons de
// validation font au moins 44 px. La proposition n'est pas validée ici : le parcours principal
// (parcours.spec.ts) s'en charge.
const LARGEUR = 360;
test.use({ viewport: { width: LARGEUR, height: 740 }, hasTouch: true, isMobile: true });

async function sansDebordement(page: Page, nom: string) {
  const largeur = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(largeur, `défilement horizontal sur ${nom}`).toBeLessThanOrEqual(LARGEUR);
}

async function cibleTactile(page: Page, nom: string) {
  const bouton = page.getByRole("button", { name: nom, exact: true }).first();
  await expect(bouton).toBeVisible();
  const box = (await bouton.boundingBox())!;
  expect(box.height, `hauteur du bouton « ${nom} »`).toBeGreaterThanOrEqual(44);
  expect(box.x + box.width, `bouton « ${nom} » dans l'écran`).toBeLessThanOrEqual(LARGEUR);
}

test("téléphone : tableau de bord, menu et fiche d'une décision à 360 px", async ({
  page,
  request,
}) => {
  // Le mildiou simulé sur z1-A1 donne une proposition (isoler la plante).
  await expect
    .poll(async () => (await (await request.get("/api/decisions?statut=proposee")).json()).length, {
      timeout: 90_000,
    })
    .toBeGreaterThan(0);

  await page.goto("/tableau?zone=z1");
  await expect(page.getByTestId("tuile").first()).toBeVisible();
  const carte = page.getByTestId("proposition").first();
  await expect(carte).toBeVisible();
  await page.waitForLoadState("networkidle");
  await sansDebordement(page, "le tableau de bord");
  await verifierAccessibilite(page, "le tableau de bord sur téléphone");
  await cibleTactile(page, "Valider");

  // Menu en tiroir : caché (hors tabulation) tant qu'il est fermé, Échap le referme.
  const menu = page.getByRole("complementary", { name: "Menu principal" });
  await expect(menu).toBeHidden();
  await page.getByRole("button", { name: "Menu" }).click();
  await expect(menu.getByRole("link", { name: "Décisions" })).toBeVisible();
  await sansDebordement(page, "le menu ouvert");
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();

  const id = (await carte.getByRole("link").first().textContent())!;
  await page.goto(`/decisions/${id}`);
  await expect(page.getByText(id, { exact: true }).first()).toBeVisible();
  await page.waitForLoadState("networkidle");
  await sansDebordement(page, "la fiche d'une décision");
  await verifierAccessibilite(page, "la fiche d'une décision sur téléphone");
  await cibleTactile(page, "Valider");
  await cibleTactile(page, "Rejeter");
  await page.getByRole("button", { name: "Rejeter", exact: true }).click();
  await expect(page.getByLabel("Motif du rejet")).toBeVisible();
  await cibleTactile(page, "Confirmer le rejet");
  await sansDebordement(page, "la fiche avec le motif de rejet");

  await page.goto("/constructeur?zone=z1");
  await expect(page.getByTestId("emplacement-z1-A1")).toContainText("tomate");
  await sansDebordement(page, "le constructeur");
  await verifierAccessibilite(page, "le constructeur sur téléphone");
});

test("téléphone : une sonde de sol étalonnée par pesée (docs/22 L10)", async ({ page }) => {
  await page.goto("/constructeur?zone=z1");
  await page.getByTestId("emplacement-z1-A2").getByText("A2", { exact: true }).click();
  await page.getByRole("button", { name: "Étalonner la sonde" }).click();
  const fiche = page.getByRole("dialog", { name: "Sonde de sol de z1-A2" });

  await fiche.getByLabel("Masse du pot sec (kg)").fill("1");
  await fiche.getByRole("button", { name: "Noter la pesée" }).click();
  const pesees = fiche.getByRole("list", { name: "Pesées" });
  await expect(pesees.getByRole("listitem")).toHaveCount(1);
  // Pot de 3 L : 45, 35 et 22 % d'eau.
  for (const [i, [masse, sonde]] of [
    ["2.35", "70"],
    ["2.05", "50"],
    ["1.66", "24"],
  ].entries()) {
    await fiche.getByLabel("Masse (kg)").fill(masse);
    await fiche.getByLabel("Sonde (%)").fill(sonde);
    await fiche.getByRole("button", { name: "Noter la pesée" }).click();
    await expect(pesees.getByRole("listitem")).toHaveCount(i + 2);
  }
  await fiche.getByLabel("Eau à −10 kPa (% du volume)").fill("25");
  await expect(fiche.getByText(/Courbe sur 3 points/)).toBeVisible();
  await sansDebordement(page, "l'étalonnage de la sonde");
  await verifierAccessibilite(page, "l'étalonnage de la sonde");
  await fiche.getByRole("button", { name: "Appliquer" }).click();
  await expect(fiche.getByRole("status")).toContainText("prochaine publication");
  await expect(fiche.getByText(/Étalonnée : le pot retient 45 %/)).toBeVisible();
});
