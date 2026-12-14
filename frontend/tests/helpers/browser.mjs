import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, afterEach } from "node:test";
import { JSDOM } from "jsdom";
import "./browser-loader.mjs";

const dom = new JSDOM("<!doctype html>", {
  url: "https://cablab.test/login",
  pretendToBeVisual: true,
});
const { window } = dom;
globalThis.window = window;
for (const name of [
  "document",
  "navigator",
  "history",
  "location",
  "localStorage",
  "sessionStorage",
  "Node",
  "Element",
  "HTMLElement",
  "HTMLInputElement",
  "HTMLTextAreaElement",
  "HTMLMediaElement",
  "Event",
  "CustomEvent",
  "MutationObserver",
  "Image",
  "DOMParser",
]) {
  Object.defineProperty(globalThis, name, { configurable: true, value: window[name] });
}
globalThis.requestAnimationFrame = window.requestAnimationFrame.bind(window);
globalThis.cancelAnimationFrame = window.cancelAnimationFrame.bind(window);
globalThis.getComputedStyle = window.getComputedStyle.bind(window);
globalThis.__APP_VERSION__ = "1.0.0";
globalThis.__OPEN_SOURCE__ = {
  license: readFileSync(new URL("../../../LICENSE", import.meta.url), "utf8"),
  notices: readFileSync(new URL("../../../NOTICE", import.meta.url), "utf8"),
  sourceUrl: "https://github.com/shushuolab/cablab",
};
window.HTMLElement.prototype.scrollIntoView = () => {};
window.scrollTo = () => {};
window.matchMedia = (media) => ({
  media,
  matches: false,
  addEventListener() {},
  removeEventListener() {},
});

// The real HTTP client runs against explicit local responses. No request leaves the test.
let routes = {};
const unexpected = [];
const assertions = [];
globalThis.fetch = async (input, init) => {
  const request = new Request(input, init);
  const url = new URL(request.url);
  const key = `${request.method} ${url.pathname}`;
  if (!Object.hasOwn(routes, key) || url.origin !== window.location.origin) {
    unexpected.push(`${request.method} ${request.url}`);
    throw new Error(`Unexpected request: ${key}`);
  }
  const handler = routes[key];
  let result;
  try {
    result = typeof handler === "function" ? await handler(request, url) : handler;
  } catch (error) {
    if (error instanceof assert.AssertionError) assertions.push(error);
    throw error;
  }
  const response = result instanceof Response ? result : Response.json(result);
  Object.defineProperty(response, "url", { value: request.url });
  return response;
};

export function mockApi(endpoints) {
  routes = endpoints;
}

export const { cleanup, render, screen, waitFor, within, fireEvent, act } =
  await import("@testing-library/react");
export const { default: userEvent } = await import("@testing-library/user-event");

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  routes = {};
  assert.deepEqual(unexpected.splice(0), [], "every HTTP request needs an explicit fixture");
  if (assertions.length)
    throw new AggregateError(assertions.splice(0), "HTTP fixture assertions failed");
});
after(() => dom.window.close());
