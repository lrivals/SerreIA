import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

// Vérification d'accessibilité des pages (docs/18 U4) : axe-core sur les règles WCAG 2.1 A et
// AA, aucune violation « critical » ou « serious » tolérée. Les violations mineures sont
// listées dans le rapport sans faire échouer le parcours. Chaque page est analysée dans les
// deux thèmes : le thème sombre suit `prefers-color-scheme` (src/index.css, variante `dark:`
// de Tailwind), émulé ici par Playwright.
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const THEMES = ["light", "dark"] as const;
type Theme = (typeof THEMES)[number];

/** Zones exclues de l'analyse, chacune avec sa raison. */
const EXCLUSIONS: string[] = [
  // Canevas Phaser de la vue jeu (docs/13) : dessiné en WebGL, sans contenu DOM à analyser.
  "[data-testid='jeu-canvas']",
];

async function themeCourant(page: Page): Promise<Theme> {
  const sombre = await page.evaluate(() => matchMedia("(prefers-color-scheme: dark)").matches);
  return sombre ? "dark" : "light";
}

/** Bascule le thème et attend la fin des transitions de couleur (`transition-colors`). */
async function poserTheme(page: Page, theme: Theme) {
  await page.emulateMedia({ colorScheme: theme });
  await page.evaluate(() =>
    Promise.all(
      document
        .getAnimations()
        .filter((a) => a instanceof CSSTransition)
        .map((a) => a.finished.catch(() => undefined)),
    ),
  );
}

async function violationsGraves(page: Page) {
  let builder = new AxeBuilder({ page }).withTags(TAGS);
  for (const selecteur of EXCLUSIONS) builder = builder.exclude(selecteur);
  const { violations } = await builder.analyze();
  return violations
    .filter((v) => v.impact === "critical" || v.impact === "serious")
    .map((v) => ({
      regle: v.id,
      impact: v.impact,
      aide: v.help,
      cibles: v.nodes.slice(0, 5).map((n) => n.target.join(" ")),
    }));
}

export async function verifierAccessibilite(page: Page, nom: string) {
  const initial = await themeCourant(page);
  const parTheme: Partial<Record<Theme, Awaited<ReturnType<typeof violationsGraves>>>> = {};
  try {
    for (const theme of THEMES) {
      await poserTheme(page, theme);
      parTheme[theme] = await violationsGraves(page);
    }
  } finally {
    await poserTheme(page, initial);
  }
  // Les deux thèmes dans un seul rapport, pour voir d'un coup ce qui casse dans l'un ou l'autre.
  expect(parTheme, `violations d'accessibilité graves sur ${nom}`).toEqual({ light: [], dark: [] });
}
