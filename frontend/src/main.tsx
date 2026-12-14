/**
 * Application entry point.
 */

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Capacitor } from "@capacitor/core";
import { instanceUrl } from "./services/instance";
import App from "./App.tsx";
import "./index.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

const useWebCache =
  !import.meta.env.DEV && !Capacitor.isNativePlatform() && !instanceUrl.startsWith("http://");
if ("serviceWorker" in navigator && !useWebCache) {
  navigator.serviceWorker
    .getRegistrations()
    .then((regs) => regs.forEach((r) => r.unregister()))
    .catch(() => {});
} else if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
