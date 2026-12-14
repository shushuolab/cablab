import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import path from "node:path";
import { legalDistribution } from "./config/legal";

// android/app/build.gradle's versionName is the single source of truth for
// the displayed app version; Vite injects it into the web bundle and About page.
const gradleSource = fs.readFileSync(path.resolve(__dirname, "android/app/build.gradle"), "utf-8");
const appVersion = /versionName\s+"([^"]+)"/.exec(gradleSource)?.[1] ?? "1.0.0";

export default defineConfig(() => {
  const legal = legalDistribution();
  return {
    define: {
      __APP_VERSION__: JSON.stringify(appVersion),
      __OPEN_SOURCE__: JSON.stringify(legal.content),
    },
    plugins: [react(), legal.plugin],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
    server: {
      watch: { ignored: ["**/android/**"] },
      host: true,
      port: 5173,
      proxy: {
        "/api": {
          target: "http://localhost:8000",
          changeOrigin: true,
          ws: true,
        },
      },
    },
  };
});
