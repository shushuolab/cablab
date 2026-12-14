import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { saveCompiledModule } from "./vm-module.mjs";

const app = new URL("../../src/", import.meta.url);
const browserEnv = {
  DEV: true,
  MODE: "test",
  PROD: false,
  VITE_API_BASE_URL: "https://cablab.test",
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { url: "data:text/javascript,", shortCircuit: true };
    const url = specifier.startsWith("@/")
      ? new URL(specifier.slice(2), app)
      : specifier.startsWith(".") && context.parentURL?.startsWith(app.href)
        ? new URL(specifier, context.parentURL)
        : null;
    if (url) {
      for (const suffix of ["", ".ts", ".tsx", "/index.ts", "/index.tsx"]) {
        if (!suffix && !/\.[^/]+$/.test(url.pathname)) continue;
        const candidate = new URL(url);
        candidate.pathname += suffix;
        if (existsSync(candidate)) return { url: candidate.href, shortCircuit: true };
      }
    }
    return nextResolve(specifier, context);
  },

  load(url, context, nextLoad) {
    if (!url.startsWith(app.href)) return nextLoad(url, context);
    const moduleUrl = new URL(url);
    const filename = fileURLToPath(moduleUrl);
    if (!/\.tsx?$/.test(filename)) {
      const value = moduleUrl.searchParams.has("raw") ? readFileSync(filename, "utf8") : url;
      return {
        format: "module",
        source: `export default ${JSON.stringify(value)}`,
        shortCircuit: true,
      };
    }

    const source = readFileSync(filename, "utf8");
    const compiled = ts.transpileModule(source, {
      fileName: filename,
      compilerOptions: {
        module: ts.ModuleKind.ESNext,
        target: ts.ScriptTarget.ES2023,
        jsx: ts.JsxEmit.ReactJSX,
        sourceMap: Boolean(process.env.NODE_V8_COVERAGE),
        inlineSources: Boolean(process.env.NODE_V8_COVERAGE),
      },
    });
    const env = source.includes("import.meta.env")
      ? `import.meta.env = ${JSON.stringify(browserEnv)};\n`
      : "";
    const generated = saveCompiledModule(
      filename,
      source,
      compiled.outputText,
      compiled.sourceMapText,
      env,
    );
    return {
      format: "module",
      source: generated.url ? `${generated.code}\n//# sourceURL=${generated.url}` : generated.code,
      shortCircuit: true,
    };
  },
});
