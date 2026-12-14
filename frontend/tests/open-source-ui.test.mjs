import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { render, screen, userEvent, within } from "./helpers/browser.mjs";

const sourceUrl = "https://github.com/shushuolab/cablab/tree/test-release";
globalThis.__OPEN_SOURCE__ = {
  license: readFileSync(new URL("../../LICENSE", import.meta.url), "utf8"),
  notices: readFileSync(new URL("../../NOTICE", import.meta.url), "utf8"),
  sourceUrl,
};
const { default: About } = await import("../src/pages/About.tsx");
const { default: OpenSource } = await import("../src/pages/OpenSource.tsx");

test("About exposes the deployed source URL and offline license text, with a working return path", async () => {
  render(
    h(
      MemoryRouter,
      { initialEntries: ["/about"] },
      h(
        Routes,
        null,
        h(Route, { path: "/about", element: h(About) }),
        h(Route, { path: "/open-source", element: h(OpenSource) }),
      ),
    ),
  );
  const user = userEvent.setup();
  const source = screen.getByRole("link", { name: "获取源码" });
  assert.equal(source.href, sourceUrl);
  assert.equal(source.target, "_blank");
  assert.ok(source.rel.includes("noopener"));
  await user.dblClick(screen.getByRole("button", { name: /开源许可证/ }));
  assert.ok(screen.getByRole("heading", { name: "开源许可证" }));
  const license = screen.getByText("AGPL-3.0 完整原文");
  await user.click(license);
  assert.equal(license.parentElement.open, true);
  assert.match(
    within(license.parentElement).getByText(/GNU AFFERO GENERAL PUBLIC LICENSE/).textContent,
    /Remote Network Interaction/,
  );
  assert.equal(screen.getByRole("link", { name: "获取源码" }).href, sourceUrl);
  await user.click(screen.getByText("第三方软件与字体声明"));
  assert.ok(screen.getByText(/Third-party software and fonts retain their own copyrights/));
  await user.click(screen.getByRole("button", { name: "返回" }));
  assert.ok(screen.getByRole("heading", { name: "关于" }));
});
