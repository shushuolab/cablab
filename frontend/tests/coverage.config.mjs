import { globSync, readFileSync } from "node:fs";
import { join, resolve, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import ts from "typescript";
import { compiledCoverageFolder } from "./helpers/vm-module.mjs";

const frontend = fileURLToPath(new URL("../", import.meta.url));
const sourceDir = join(frontend, "src");
const runtimeSources = new Map();
for (const relativeFile of globSync("**/*.{ts,tsx}", { cwd: sourceDir })) {
  if (relativeFile.endsWith(".d.ts")) continue;

  const filename = join(sourceDir, relativeFile);
  const { outputText, sourceMapText } = ts.transpileModule(readFileSync(filename, "utf8"), {
    fileName: filename,
    compilerOptions: {
      module: ts.ModuleKind.ESNext,
      target: ts.ScriptTarget.ES2023,
      jsx: ts.JsxEmit.ReactJSX,
      removeComments: true,
      sourceMap: true,
      inlineSources: true,
    },
  });
  const executable = outputText.replace(/\/\/# sourceMappingURL=.*$/, "").trim();
  if (!executable || executable === "export {};") continue;

  const sourceMap = JSON.parse(sourceMapText);
  sourceMap.sources = [pathToFileURL(filename).href];
  runtimeSources.set(filename, { source: outputText, sourceMap });
}

export default {
  name: "CabLab App",
  baseDir: frontend,
  outputDir: join(frontend, "coverage"),
  reports: ["console-summary", "v8-json", "v8"],
  entryFilter({ url }) {
    const compiledDir = join(process.env.NODE_V8_COVERAGE, compiledCoverageFolder);
    return (
      url.startsWith(pathToFileURL(compiledDir + sep).href) ||
      (url.startsWith("file:") && runtimeSources.has(fileURLToPath(url)))
    );
  },
  outputFilter: ({ sourcePath }) => runtimeSources.has(resolve(frontend, sourcePath)),
  all: {
    dir: sourceDir,
    filter: (filename) => runtimeSources.has(filename),
    transformer(entry) {
      const compiled = runtimeSources.get(fileURLToPath(entry.url));
      entry.source = compiled.source;
      entry.sourceMap = compiled.sourceMap;
    },
  },
  onEnd({ summary, files }) {
    if (files.length !== runtimeSources.size) {
      throw new Error(
        `Expected ${runtimeSources.size} App source files, received ${files.length}.`,
      );
    }
    const thresholds = { lines: 80, branches: 70 };
    const failures = [];
    for (const [metric, minimum] of Object.entries(thresholds)) {
      const result = summary[metric];
      const percent = (100 * result?.covered) / result?.total;
      if (!Number.isFinite(percent) || percent < minimum) {
        failures.push(`${metric}: ${result?.pct ?? "missing"}%, requires ${minimum}%`);
      }
    }
    if (failures.length) throw new Error(`App coverage below minimum: ${failures.join(", ")}`);
  },
};
