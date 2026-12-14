import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { Script } from "node:vm";
import ts from "typescript";

export const compiledCoverageFolder = "compiled-modules";

export function compileTestModule(file, { target = "ES2022", transformSource } = {}) {
  const filename = file instanceof URL ? fileURLToPath(file) : file;
  const source = readFileSync(filename, "utf8");
  const coverageDir = process.env.NODE_V8_COVERAGE;
  const { outputText, sourceMapText } = ts.transpileModule(
    transformSource ? transformSource(source) : source,
    {
      fileName: filename,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget[target],
        jsx: ts.JsxEmit.ReactJSX,
        sourceMap: Boolean(coverageDir),
        inlineSources: Boolean(coverageDir),
      },
    },
  );
  const generated = saveCompiledModule(filename, source, outputText, sourceMapText);
  return new Script(generated.code, { filename: generated.url ?? filename });
}

export function saveCompiledModule(filename, source, outputText, sourceMapText, prelude = "") {
  const coverageDir = process.env.NODE_V8_COVERAGE;
  if (!coverageDir) return { code: prelude + outputText };

  // Use a file URL for generated code so V8 and the reporter can find the exact source map.
  const map = JSON.parse(sourceMapText);
  map.sources = [pathToFileURL(filename).href];
  map.sourcesContent = [source];
  if (prelude) map.mappings = ";" + map.mappings;
  const inlineMap = Buffer.from(JSON.stringify(map)).toString("base64");
  const code =
    prelude +
    outputText.replace(
      /\/\/# sourceMappingURL=.*$/,
      `//# sourceMappingURL=data:application/json;base64,${inlineMap}`,
    );
  const directory = join(coverageDir, compiledCoverageFolder, String(process.pid));
  const hash = createHash("sha256").update(code).digest("hex");
  const generatedFile = join(directory, `${hash}.js`);
  mkdirSync(directory, { recursive: true });
  writeFileSync(generatedFile, code);
  return { code, url: pathToFileURL(generatedFile).href };
}
