import { expect, test } from "@playwright/test";
import { verifierAccessibilite } from "./axe";

// Create a zone → add an emplacement → drop a plant → publish the configuration →
// see a simulated decision → validate a proposal (docs/12 §6).
test("parcours constructeur puis validation d'une proposition", async ({ page, request }) => {
  await page.goto("/constructeur?zone=z1");
  await expect(page.getByTestId("emplacement-z1-A1")).toContainText("tomate");
  await verifierAccessibilite(page, "le constructeur");

  await page.getByRole("button", { name: "Zone", exact: true }).click();
  await page.getByLabel("Nom").fill("Semis e2e");
  await page.getByRole("button", { name: "Créer" }).click();
  await expect(page).toHaveURL(/zone=z3/);

  await page.getByRole("button", { name: "Créer l'emplacement A1" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Créer" }).click();
  const cell = page.getByTestId("emplacement-z3-A1");
  await expect(cell).toContainText("vide");

  // Glisser à la souris (@dnd-kit, docs/18 U5) : quelques pixels avant que le glisser démarre,
  // puis un déplacement par étapes jusqu'à la cellule.
  const depart = (await page.getByTestId("palette-tomate").boundingBox())!;
  const arrivee = (await cell.boundingBox())!;
  await page.mouse.move(depart.x + depart.width / 2, depart.y + depart.height / 2);
  await page.mouse.down();
  await page.mouse.move(depart.x + depart.width / 2 + 10, depart.y + depart.height / 2, {
    steps: 2,
  });
  await page.mouse.move(arrivee.x + arrivee.width / 2, arrivee.y + arrivee.height / 2, {
    steps: 10,
  });
  await page.mouse.up();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Nouvelle plante sur z3-A1");
  await verifierAccessibilite(page, "la boîte « Nouvelle plante »");
  await dialog.getByRole("button", { name: "Planter" }).click();
  await expect(cell).toContainText("tomate");
  await expect(page.getByRole("complementary", { name: "Emplacement z3-A1" })).toBeVisible();

  await page.getByRole("button", { name: "Publier la configuration" }).click();
  await expect(page.getByRole("dialog")).toContainText("z3-A1");
  await page.getByRole("dialog").getByRole("button", { name: "Publier" }).click();
  await expect(page.getByRole("dialog")).toContainText(/Configuration v\d+ publiée/);
  await page.keyboard.press("Escape");

  // The simulated mildew on z1-A1 gives a proposal (isolate the plant).
  await expect
    .poll(async () => (await (await request.get("/api/decisions?statut=proposee")).json()).length, {
      timeout: 90_000,
    })
    .toBeGreaterThan(0);
  await page.goto("/tableau?zone=z1");
  await expect(page.getByTestId("tuile").first()).toBeVisible();
  await verifierAccessibilite(page, "le tableau de bord");
  const card = page.getByTestId("proposition").first();
  const id = (await card.getByRole("link").first().textContent())!;
  await card.getByRole("button", { name: "Valider" }).click();

  await page.goto(`/decisions/${id}`);
  await expect(page.getByText(/validée|exécutée|terminée/).first()).toBeVisible();
  await expect(page.getByText("[validée par ui:ui]", { exact: false })).toBeVisible();
  await verifierAccessibilite(page, "la fiche d'une décision");
});

// Les autres pages principales, telles qu'ouvertes depuis le menu (docs/18 U4).
const PAGES: [string, string, RegExp][] = [
  ["/decisions", "le journal des décisions", /Journal des décisions/],
  ["/equipements", "les équipements", /Équipements/],
  ["/consommation", "la consommation", /Consommation/],
  ["/arbre", "l'arbre des actions", /Arbre/],
  ["/systeme", "l'écran Système", /Système/],
];

for (const [url, nom, titre] of PAGES) {
  test(`accessibilité : ${nom}`, async ({ page }) => {
    await page.goto(url);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(titre);
    await page.waitForLoadState("networkidle");
    await verifierAccessibilite(page, nom);
  });
}

// Emplacements couverts par un capteur, choisis dans sa fiche (docs/12 §2.2).
test("choisir les emplacements couverts par un capteur", async ({ page }) => {
  await page.goto("/equipements?zone=z1");
  const ligne = page.getByRole("row", { name: /scd41-z1/ });
  await expect(ligne).toContainText("z1-A2");
  await page.getByRole("button", { name: "Modifier scd41-z1" }).click();
  await page.getByRole("checkbox", { name: /toute la zone/ }).uncheck();
  await page.getByRole("checkbox", { name: "z1-A2" }).uncheck();
  await verifierAccessibilite(page, "la fiche d'un capteur");
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await expect(ligne).not.toContainText("z1-A2");
  await expect(ligne).toContainText("z1-A1");
});

// Récolte saisie dans la page Consommation, puis consommation par kg (docs/22 L15).
test("saisir une récolte donne la consommation par kg", async ({ page }) => {
  await page.goto("/consommation");
  await expect(page.getByText("Aucune récolte sur la période.")).toBeVisible();
  await page.getByRole("button", { name: "Récolte", exact: true }).click();
  await page.getByLabel("Plante").selectOption("tomate-1");
  await page.getByLabel("Masse (g)").fill("500");
  await verifierAccessibilite(page, "la saisie d'une récolte");
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await expect(page.getByText("0,5 kg")).toBeVisible();
  await expect(page.getByRole("cell", { name: "z1-A1" })).toBeVisible();
  await verifierAccessibilite(page, "la consommation avec une récolte");
});
