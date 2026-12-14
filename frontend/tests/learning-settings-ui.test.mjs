import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h, useState } from "react";
import { act, fireEvent, render, screen, userEvent, waitFor, within } from "./helpers/browser.mjs";

const { default: LearningSettingsSheet } =
  await import("../src/components/guided/LearningSettingsSheet.tsx");
const { goalMemoryKey, readGoalMemory } = await import("../src/utils/goalConversationMemory.ts");

const ownerId = "photography";
const minutesKey = goalMemoryKey(ownerId, "minutes-edit");
const prefsKey = goalMemoryKey(ownerId, "preferences-edit");
const preferences = { style_tags: ["图文"], style_note: null, general_notes: [] };

function renderSettings(options) {
  function SettingsFixture() {
    const [open, setOpen] = useState(true);
    return open
      ? h(LearningSettingsSheet, {
          ownerId,
          minutes: 15,
          preferences,
          busy: false,
          onMinutes: async () => true,
          onPreferences: async () => true,
          onClose: () => setOpen(false),
          ...options,
        })
      : h("button", { onClick: () => setOpen(true) }, "重新打开设置");
  }
  render(h(SettingsFixture));
  return userEvent.setup();
}

test("a pending duration change is followed by the last preset rather than intermediate taps", async () => {
  const first = Promise.withResolvers();
  const sent = [];
  const user = renderSettings({
    onMinutes: (value) => {
      sent.push(value);
      return sent.length === 1 ? first.promise : Promise.resolve(true);
    },
    onRestart: () => assert.fail("A preset must not restart the session"),
  });
  const sheet = within(screen.getByRole("dialog", { name: "学习设置" }));
  await user.click(sheet.getByRole("button", { name: "30分钟" }));
  assert.ok(sheet.getByRole("status", { name: "正在更新时长" }));
  assert.equal(sheet.getByRole("button", { name: "重新开始" }).disabled, true);
  await user.click(sheet.getByRole("button", { name: "45分钟" }));
  await user.click(sheet.getByRole("button", { name: "60分钟" }));
  assert.deepEqual(sent, [30]);
  assert.equal(readGoalMemory(minutesKey, null), "60");
  await act(async () => first.resolve(true));
  await waitFor(() => {
    assert.deepEqual(sent, [30, 60]);
    assert.ok(sheet.queryByRole("status", { name: "正在更新时长" }) === null);
    assert.equal(readGoalMemory(minutesKey, "missing"), null);
  });
  assert.equal(sheet.getByRole("button", { name: "60分钟" }).getAttribute("aria-pressed"), "true");
});

test("invalid durations stay local and a failed save survives closing and reopening", async () => {
  const sent = [];
  const user = renderSettings({
    onMinutes: async (value) => {
      sent.push(value);
      return sent.length > 1;
    },
  });
  await user.click(screen.getByRole("button", { name: "自定义" }));
  const input = screen.getByRole("textbox", { name: "自定义时长" });
  await user.click(input);
  fireEvent.change(input, { target: { value: "181" } });
  fireEvent.keyDown(input, { key: "Enter" });
  assert.match(screen.getByRole("alert").textContent, /请输入5–180分钟/);
  assert.deepEqual(sent, []);
  assert.ok(screen.queryByRole("button", { name: "重试" }) === null);

  await user.click(input);
  fireEvent.change(input, { target: { value: "33" } });
  fireEvent.keyDown(input, { key: "Enter" });
  assert.match((await screen.findByRole("alert")).textContent, /时长未更新/);
  assert.deepEqual(sent, [33]);
  await user.click(screen.getByRole("button", { name: "关闭" }));
  await user.click(screen.getByRole("button", { name: "重新打开设置" }));
  await user.click(screen.getByRole("button", { name: "自定义" }));
  assert.equal(screen.getByRole("textbox", { name: "自定义时长" }).value, "33");
  await user.click(screen.getByRole("button", { name: "重试" }));
  await waitFor(() => {
    assert.deepEqual(sent, [33, 33]);
    assert.ok(screen.queryByRole("alert") === null);
    assert.equal(readGoalMemory(minutesKey, "missing"), null);
  });
});

test("preference edits deduplicate tags and save Chinese composition after it commits", async () => {
  const sent = [];
  const user = renderSettings({
    onPreferences: async (value) => {
      sent.push(value);
      return true;
    },
  });
  const tag = screen.getByRole("textbox", { name: "添加偏好" });
  await user.click(tag);
  fireEvent.change(tag, { target: { value: "图文" } });
  fireEvent.keyDown(tag, { key: "Enter" });
  assert.deepEqual(sent, []);
  assert.equal(tag.value, "");
  fireEvent.change(tag, { target: { value: "实例" } });
  fireEvent.keyDown(tag, { key: "Enter" });
  await waitFor(() => assert.deepEqual(sent, [{ ...preferences, style_tags: ["图文", "实例"] }]));
  await user.click(screen.getByRole("button", { name: "移除图文" }));
  await waitFor(() => assert.deepEqual(sent.at(-1).style_tags, ["实例"]));

  const note = screen.getByRole("textbox", { name: "补充要求" });
  await user.click(note);
  fireEvent.compositionStart(note);
  fireEvent.change(note, { target: { value: "qingduo" } });
  assert.equal(sent.length, 2);
  assert.equal(readGoalMemory(prefsKey, "missing"), null);
  fireEvent.change(note, { target: { value: "请多用实拍示例\n 附上练习 " } });
  fireEvent.compositionEnd(note);
  fireEvent.blur(note);
  await waitFor(() =>
    assert.deepEqual(sent.at(-1), {
      style_tags: ["实例"],
      style_note: null,
      general_notes: ["请多用实拍示例", "附上练习"],
    }),
  );
  assert.equal(sent.length, 3);
});
