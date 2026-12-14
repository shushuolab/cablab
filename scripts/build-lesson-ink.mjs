/** Rebuild checked-in geometry runtime after changing the pinned frontend ink libraries. */
import { rolldown } from "../frontend/node_modules/rolldown/dist/index.mjs";
import { fileURLToPath } from "node:url";
import { readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";

const root = fileURLToPath(new URL("../", import.meta.url));
const bundle = await rolldown({ input: root + "scripts/lesson-ink-entry.mjs" });
await bundle.write({
  file: root + "backend/app/assets/lesson-ink.js",
  format: "iife",
  name: "LessonInk",
  minify: true,
});
await bundle.close();
const licenses = ["roughjs", "perfect-freehand", "path-data-parser", "points-on-path", "points-on-curve"];
const manifest = {};
for (const name of licenses) {
  const folder = root + "frontend/node_modules/" + name + "/";
  manifest[name] = JSON.parse(readFileSync(folder + "package.json", "utf8")).version;
}
writeFileSync(root + "backend/app/assets/INK-LICENSES.txt", licenses.map((name) => {
  const folder = root + "frontend/node_modules/" + name + "/";
  let license;
  for (const file of ["LICENSE", "LICENSE.txt", "LICENSE.md", "license"]) {
    try { license = readFileSync(folder + file, "utf8"); break; } catch { /* Try the package's alternative filename. */ }
  }
  if (!license) throw new Error("Missing license for " + name);
  return name + " " + manifest[name] + "\n\n" + license;
}).join("\n\n"));
writeFileSync(root + "backend/app/assets/lesson-ink-meta.json", JSON.stringify({
  packages: manifest,
  sha256: createHash("sha256").update(readFileSync(root + "backend/app/assets/lesson-ink.js")).digest("hex"),
  rebuild: "npm ci --prefix frontend && node scripts/build-lesson-ink.mjs",
  runtime: "quickjs 1.19.4; no Node, DOM, network or filesystem API exposed",
}, null, 2) + "\n");
