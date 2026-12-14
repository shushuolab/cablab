import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { CapacitorConfig } from "@capacitor/cli";

// 开发时可在本机覆盖 server 和 android 配置。独立安装的调试包使用下面的默认值。
const LOCAL_OVERRIDE_FILE = join(__dirname, "capacitor.config.local.json");

function loadLocalOverride(): Partial<CapacitorConfig> {
  if (!existsSync(LOCAL_OVERRIDE_FILE)) {
    return {};
  }
  try {
    return JSON.parse(readFileSync(LOCAL_OVERRIDE_FILE, "utf8")) as Partial<CapacitorConfig>;
  } catch (e) {
    console.warn(`[capacitor.config] 本地覆盖配置解析失败，已忽略: ${String(e)}`);
    return {};
  }
}

const localOverride = loadLocalOverride();

const config: CapacitorConfig = {
  appId: "cn.cablab.community",
  appName: "CabLab 社区版",
  webDir: "dist",
  zoomEnabled: false,
  server: {
    androidScheme: "https",
    ...localOverride.server,
  },
  android: {
    backgroundColor: "#ffffff",
    ...localOverride.android,
  },
};

export default config;
