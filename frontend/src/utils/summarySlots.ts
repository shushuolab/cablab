import type { SummarySlots } from "@/types/session";

/**
 * 解析 AI 小结正文为固定槽位。
 *
 * 新版正文是 {overall, highlight, suggestion} 的 JSON 字符串; 旧会话的
 * Markdown 正文或任何解析失败都返回 null, 调用方应以 MarkdownText 兜底渲染。
 * 仅当解析出「overall 为非空字符串的普通对象」才认定为新版格式 ——
 * 这条防线让恰好以 { 开头的旧文本安全落到 null。
 */
export function parseSummarySlots(content: string | null): SummarySlots | null {
  if (!content) return null;
  const text = content.trim();
  if (!text.startsWith("{")) return null;

  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof data !== "object" || data === null || Array.isArray(data)) return null;

  const raw = data as Record<string, unknown>;
  if (typeof raw.overall !== "string" || raw.overall.trim() === "") return null;

  const slot = (v: unknown): string => (typeof v === "string" ? v.trim() : "");
  return {
    overall: raw.overall.trim(),
    highlight: slot(raw.highlight),
    suggestion: slot(raw.suggestion),
  };
}
