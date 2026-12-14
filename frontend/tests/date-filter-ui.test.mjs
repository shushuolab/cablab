import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h, useState } from "react";
import { render, screen, userEvent } from "./helpers/browser.mjs";

const { default: DateFilter } = await import("../src/components/DateFilter.tsx");
const { default: DateRangePicker } = await import("../src/components/ui/DateRangePicker.tsx");

function StatefulFilter({ onChange }) {
  const [value, setValue] = useState(null);
  return h(DateFilter, {
    value,
    onChange: (range) => {
      setValue(range);
      onChange(range);
    },
  });
}

test("date shortcuts apply inclusive local periods at a Sunday and month boundary", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date(2026, 0, 31, 12) });
  let selected;
  render(h(StatefulFilter, { onChange: (value) => (selected = value) }));
  const user = userEvent.setup();
  let label = "全部日期";
  for (const [preset, start, end] of [
    ["昨天", "2026-01-30", "2026-01-30"],
    ["本月", "2026-01-01", "2026-01-31"],
    ["上月", "2025-12-01", "2025-12-31"],
    ["最近7天", "2026-01-25", "2026-01-31"],
    ["最近30天", "2026-01-02", "2026-01-31"],
  ]) {
    await user.click(screen.getByRole("button", { name: label }));
    await user.click(screen.getByRole("button", { name: preset }));
    assert.deepEqual(selected, { date_from: start, date_to: end }, preset);
    label = start === end ? start : `${start} 至 ${end}`;
    assert.ok(screen.queryByRole("dialog") === null);
  }
  t.mock.timers.setTime(new Date(2026, 4, 31, 12).getTime());
  for (const [preset, start, end] of [
    ["今天", "2026-05-31", "2026-05-31"],
    ["上月", "2026-04-01", "2026-04-30"],
    ["本周", "2026-05-25", "2026-05-31"],
    ["上周", "2026-05-18", "2026-05-24"],
  ]) {
    await user.click(screen.getByRole("button", { name: label }));
    await user.click(screen.getByRole("button", { name: preset }));
    assert.deepEqual(selected, { date_from: start, date_to: end }, preset);
    label = start === end ? start : `${start} 至 ${end}`;
  }
  await user.click(screen.getByRole("button", { name: label }));
  await user.click(screen.getByRole("button", { name: "全部日期" }));
  assert.equal(selected, null);
  assert.ok(screen.queryByRole("dialog") === null);
});

test("calendar switches years and handles reverse and same-day selection without committing a cancelled draft", async () => {
  const calls = [];
  const user = userEvent.setup();
  render(
    h(DateRangePicker, {
      value: { date_from: "2024-02-20", date_to: "2024-02-23" },
      onConfirm: (range) => calls.push(range),
      onClose: () => calls.push("closed"),
    }),
  );
  assert.equal(
    screen.getByRole("button", { name: "2024年2月21日" }).getAttribute("aria-pressed"),
    "true",
  );
  await user.click(screen.getByRole("button", { name: "选择年月" }));
  assert.equal(screen.getByRole("button", { name: "2月" }).getAttribute("aria-pressed"), "true");
  await user.click(screen.getByRole("button", { name: "上一年" }));
  await user.click(screen.getByRole("button", { name: "下一年" }));
  await user.click(screen.getByRole("button", { name: "返回日期选择" }));
  await user.click(screen.getByRole("button", { name: "下个月" }));
  await user.click(screen.getByRole("button", { name: "上个月" }));
  await user.click(screen.getByRole("button", { name: "2024年2月29日" }));
  assert.equal(screen.getByRole("button", { name: "确定" }).disabled, true);
  assert.match(screen.getByRole("status").textContent, /请选择结束日期/);
  await user.click(screen.getByRole("button", { name: "2024年2月27日" }));
  await user.click(screen.getByRole("button", { name: "确定" }));
  assert.deepEqual(calls, [{ date_from: "2024-02-27", date_to: "2024-02-29" }]);
  await user.click(screen.getByRole("button", { name: /开始日期\s*2024/ }));
  await user.click(screen.getByRole("button", { name: /2024年2月28日/ }));
  await user.click(screen.getByRole("button", { name: /2024年2月28日/ }));
  await user.click(screen.getByRole("button", { name: "确定" }));
  assert.deepEqual(calls[1], { date_from: "2024-02-28", date_to: "2024-02-28" });
  await user.click(screen.getByRole("button", { name: "2024年2月25日" }));
  await user.keyboard("{Escape}");
  assert.equal(calls.length, 3);
  assert.equal(calls[2], "closed");
});
