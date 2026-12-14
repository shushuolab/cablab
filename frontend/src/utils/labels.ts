/**
 * Chinese label mappings for backend enum values.
 */

export const outlineStatusMap: Record<string, string> = {
  draft: "草稿",
  active: "进行中",
};

export const questionTypeMap: Record<string, string> = {
  choice_single: "单选",
  true_false: "判断",
  sequence: "顺序重建",
  locate_correct: "定位纠错",
  classification: "归类整理",
};

/**
 * 答案展示映射: 判断题 true/false → 正确/错误 (大小写不敏感);
 * 其余值 (选项字母、自由文本) 原样透传。
 */
export function formatAnswerDisplay(questionType: string, answer: string): string {
  if (questionType !== "true_false") return answer;
  const normalized = answer.trim().toLowerCase();
  if (["true", "t", "yes", "y", "正确", "对"].includes(normalized)) return "正确";
  if (["false", "f", "no", "n", "错误", "错"].includes(normalized)) return "错误";
  return answer;
}

export const sessionStatusMap: Record<string, string> = {
  in_progress: "进行中",
  completed: "已完成",
  expired: "已过期",
};
