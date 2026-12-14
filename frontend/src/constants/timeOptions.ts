/**
 * 创建向导共享选项常量。
 *
 * TIME_OPTIONS 同时被自由输入的时长步骤(CreateOutlinePlanTime)与
 * AI 引导创建的时长卡(TimePickCard)使用 — 两条路径的时长档位保持一致。
 */

export const TIME_OPTIONS = [
  { minutes: 15, label: "快速" },
  { minutes: 30, label: "适中" },
  { minutes: 45, label: "专注" },
  { minutes: 60, label: "密集" },
];
