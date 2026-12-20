// Analyse statique du front (docs/18 U4) : `npm run lint`.
// typescript-eslint (règles recommandées), règles des hooks React et accessibilité (jsx-a11y).
// La mise en forme est laissée à Prettier (`npm run format`), aucune règle de style ici.
import js from "@eslint/js";
import jsxA11y from "eslint-plugin-jsx-a11y";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: [
      "dist/",
      "dev-dist/",
      "coverage/",
      "test-results/",
      "playwright-report/",
      "public/",
      // Généré par `make openapi` (openapi-typescript).
      "src/api/schema.d.ts",
    ],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: { globals: globals.browser },
    plugins: { "react-hooks": reactHooks, "jsx-a11y": jsxA11y },
    rules: {
      ...jsxA11y.flatConfigs.recommended.rules,
      // Règles classiques des hooks. Les règles « React Compiler » de la v7 (purity, refs,
      // set-state-in-effect...) ne sont pas activées : le projet n'utilise pas le compilateur.
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
    },
  },
  {
    // Outils et configurations exécutés par Node.
    files: ["*.{js,ts}", "scripts/**/*.{js,mjs}", "e2e/**/*.ts"],
    languageOptions: { globals: globals.node },
  },
  {
    rules: {
      // `_` en tête signale un paramètre ou une variable volontairement inutilisés.
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrorsIgnorePattern: "^_" },
      ],
    },
  },
);
