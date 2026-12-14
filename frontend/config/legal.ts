import fs from "node:fs";
import path from "node:path";
import type { Plugin } from "vite";

const frontend = path.resolve(import.meta.dirname, "..");
const root = path.resolve(frontend, "..");
const sourceUrl = "https://github.com/shushuolab/cablab";
const licenseFile = /^(licen[sc]e|copying|notice|copyright)(?:[._-].*)?$/i;

/** Collect the installed production dependencies, including transitive packages. */
function dependencyNotices(): string {
  const lock = JSON.parse(fs.readFileSync(path.join(frontend, "package-lock.json"), "utf8"));
  const sections: string[] = [];
  for (const [location, entry] of Object.entries(lock.packages) as [
    string,
    { dev?: boolean; link?: boolean },
  ][]) {
    if (!location || entry.dev || entry.link) continue;
    const directory = path.resolve(frontend, location);
    if (!directory.startsWith(frontend + path.sep)) throw new Error("Invalid dependency location");
    const manifest = path.join(directory, "package.json");
    if (!fs.existsSync(manifest)) continue; // Optional packages for another platform.
    const pkg = JSON.parse(fs.readFileSync(manifest, "utf8"));
    const texts = fs
      .readdirSync(directory, { withFileTypes: true })
      .filter((file) => file.isFile() && licenseFile.test(file.name))
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((file) => `${file.name}\n\n${fs.readFileSync(path.join(directory, file.name), "utf8")}`);
    if (!texts.length && ["rehype-katex", "remark-math"].includes(pkg.name)) {
      texts.push(fs.readFileSync(path.join(root, "licenses/remark-math-MIT.txt"), "utf8"));
    }
    if (!texts.length) throw new Error(`Missing license text for ${pkg.name}@${pkg.version}`);
    sections.push(
      `${pkg.name}@${pkg.version}\nLicense: ${pkg.license ?? "See license text"}\n` +
        `Source: https://www.npmjs.com/package/${pkg.name}/v/${pkg.version}\n\n${texts.join("\n\n")}`,
    );
  }
  return sections.join("\n\n============================================================\n\n");
}

export function legalDistribution() {
  const license = fs.readFileSync(path.join(root, "LICENSE"), "utf8");
  const notice = fs.readFileSync(path.join(root, "NOTICE"), "utf8");
  const notices = [
    notice,
    fs.readFileSync(path.join(root, "backend/app/assets/INK-LICENSES.txt"), "utf8"),
    fs.readFileSync(path.join(root, "backend/app/assets/HANDWRITING-LICENSE.txt"), "utf8"),
    dependencyNotices(),
  ].join("\n\n============================================================\n\n");
  const assets: Record<string, string> = {
    "legal/LICENSE.txt": license,
    "legal/NOTICE.txt": notice,
    "legal/THIRD-PARTY-NOTICES.txt": notices,
  };
  const plugin: Plugin = {
    name: "cablab-legal-assets",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const asset = assets[(req.url ?? "").split("?")[0].replace(/^\//, "")];
        if (asset === undefined) return next();
        res.setHeader("Content-Type", "text/plain; charset=utf-8");
        res.end(asset);
      });
    },
    generateBundle() {
      for (const [fileName, text] of Object.entries(assets)) {
        this.emitFile({ type: "asset", fileName, source: text });
      }
    },
  };
  return { plugin, content: { license, notices, sourceUrl } };
}
