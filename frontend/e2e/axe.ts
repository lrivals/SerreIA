import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

// Vérification d'accessibilité des pages (docs/18 U4) : axe-core sur les règles WCAG 2.1 A et
// AA, aucune violation « critical » ou « serious » tolérée. Les violations mineures sont
// listées dans le rapport sans faire échouer le parcours.
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

/** Zones exclues de l'analyse, chacune avec sa raison. */
const EXCLUSIONS: string[] = [
  // Canevas Phaser de la vue jeu (docs/13) : dessiné en WebGL, sans contenu DOM à analyser.
  "[data-testid='jeu-canvas']",
];

export async function verifierAccessibilite(page: Page, nom: string) {
  let builder = new AxeBuilder({ page }).withTags(TAGS);
  for (const selecteur of EXCLUSIONS) builder = builder.exclude(selecteur);
  const { violations } = await builder.analyze();
  const graves = violations
    .filter((v) => v.impact === "critical" || v.impact === "serious")
    .map((v) => ({
      regle: v.id,
      impact: v.impact,
      aide: v.help,
      cibles: v.nodes.slice(0, 5).map((n) => n.target.join(" ")),
    }));
  expect(graves, `violations d'accessibilité graves sur ${nom}`).toEqual([]);
}
