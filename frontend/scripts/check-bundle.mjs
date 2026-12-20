#!/usr/bin/env node
// Bundle size budget (docs/18 U2): fails when the entry chunk of the last `vite build`
// is over the limit (raw, minified, not gzipped; kB = 1000 bytes like Vite prints them).
// Also prints what the first page load fetches (entry + modulepreload links).
//   node scripts/check-bundle.mjs [--max-kb 300] [--dist dist]
import { readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(name);
  return i >= 0 && args[i + 1] ? args[i + 1] : fallback;
};
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const dist = path.resolve(root, opt("--dist", "dist"));
const maxKb = Number(opt("--max-kb", "300"));

let html;
try {
  html = readFileSync(path.join(dist, "index.html"), "utf8");
} catch {
  console.error(
    `check-bundle: ${path.join(dist, "index.html")} introuvable, lancer d'abord \`npm run build\`.`,
  );
  process.exit(2);
}

const entry = html.match(/<script[^>]*type="module"[^>]*src="([^"]+)"/)?.[1];
if (!entry) {
  console.error('check-bundle: pas de <script type="module"> dans index.html.');
  process.exit(2);
}
const preloads = [...html.matchAll(/<link[^>]*rel="modulepreload"[^>]*href="([^"]+)"/g)].map(
  (m) => m[1],
);

const kb = (n) => (n / 1000).toFixed(2);
const measure = (url) => {
  const file = path.join(dist, url.replace(/^\//, ""));
  return { url, raw: statSync(file).size, gzip: gzipSync(readFileSync(file)).length };
};

const first = [entry, ...preloads].map(measure);
for (const f of first)
  console.log(
    `${f === first[0] ? "entrée " : "préchargé"}  ${kb(f.raw).padStart(9)} kB  gzip ${kb(f.gzip).padStart(8)} kB  ${f.url}`,
  );
const total = first.reduce((a, f) => ({ raw: a.raw + f.raw, gzip: a.gzip + f.gzip }), {
  raw: 0,
  gzip: 0,
});
console.log(`premier chargement (JS) : ${kb(total.raw)} kB, gzip ${kb(total.gzip)} kB`);

const { raw } = first[0];
if (raw > maxKb * 1000) {
  console.error(`check-bundle: ÉCHEC, chunk d'entrée ${kb(raw)} kB > ${maxKb} kB.`);
  process.exit(1);
}
console.log(`check-bundle: OK, chunk d'entrée ${kb(raw)} kB <= ${maxKb} kB.`);
