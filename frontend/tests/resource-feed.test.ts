import assert from "node:assert/strict";
import test from "node:test";
import type { ResourceItem } from "../src/services/resources.ts";
import { mergeResourceItems } from "../src/utils/resourceFeed.ts";

const item = (id: string, content_at?: string | null): ResourceItem => ({
  id,
  source: "web",
  title: id,
  publisher: "",
  url: `https://example.com/${id}`,
  cover_available: false,
  cover_version: null,
  content_at,
});

test("head refresh and pagination merge in descending content time, with missing dates last", () => {
  const old = [item("middle", "2025-06-01T00:00:00Z"), item("unknown")];
  const head = [item("new", "2026-01-01T00:00:00Z"), ...old];
  const tail = [item("old", "2024-01-01T00:00:00Z"), item("invalid", "bad-date")];
  assert.deepEqual(
    mergeResourceItems(head, old, tail).map((i) => i.id),
    ["new", "middle", "old", "unknown", "invalid"],
  );
});

test("fresh data wins over stale duplicates and an updated date changes its position", () => {
  const old = [item("a", "2025-01-01T00:00:00Z"), item("b", "2024-01-01T00:00:00Z")];
  const fresh = { ...item("b", "2026-01-01T00:00:00Z"), title: "更新后的内容" };
  const merged = mergeResourceItems([fresh], old);
  assert.deepEqual(
    merged.map((i) => i.id),
    ["b", "a"],
  );
  assert.equal(merged[0], fresh);
  assert.equal(old[0]?.id, "a");
});

test("equal timestamps keep the order supplied by the server across pages", () => {
  const date = "2026-01-01T00:00:00Z";
  assert.deepEqual(
    mergeResourceItems([item("c", date), item("a", date)], [item("b", date)]).map((i) => i.id),
    ["c", "a", "b"],
  );
});
