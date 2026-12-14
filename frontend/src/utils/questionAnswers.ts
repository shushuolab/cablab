import type { QuestionAnswer, QuestionContent, QuestionType } from "../types/session";

export const interactiveTypes = new Set<QuestionType>([
  "sequence",
  "locate_correct",
  "classification",
]);

export function formatQuestionAnswer(
  type: string,
  content: QuestionContent,
  answer: QuestionAnswer | null | undefined,
): string {
  if (answer == null || answer === "") return "未作答";
  if (type === "true_false") return answer === "true" ? "正确" : "错误";
  if (type === "choice_single") {
    const option = content.options?.find((o) => o.label === answer);
    return option ? `${option.label}. ${option.text}` : "未作答";
  }
  const texts = Object.fromEntries(
    [
      ...(content.items ?? []),
      ...(content.segments ?? []),
      ...(content.corrections ?? []),
      ...(content.categories ?? []),
    ].map((i) => [i.id, i.text]),
  );
  if (type === "sequence" && Array.isArray(answer))
    return answer.map((id) => texts[id] ?? "未知条目").join(" → ");
  if (typeof answer === "object" && !Array.isArray(answer)) {
    if (type === "locate_correct")
      return `${texts[answer.segment_id ?? ""] ?? "未选择句子"} → ${texts[answer.option_id ?? ""] ?? "未选择修正"}`;
    if (type === "classification")
      return (
        content.items
          ?.map((item) => `${item.text}：${texts[answer[item.id] ?? ""] ?? "未归类"}`)
          .join("；") ?? "未作答"
      );
  }
  return "未作答";
}

export function answerComplete(
  type: QuestionType,
  content: QuestionContent,
  answer: QuestionAnswer,
): boolean {
  if (type === "sequence")
    return (
      Array.isArray(answer) &&
      answer.length === content.items?.length &&
      new Set(answer).size === answer.length &&
      answer.every((id) => content.items?.some((item) => item.id === id))
    );
  if (typeof answer !== "object" || Array.isArray(answer)) return false;
  if (type === "locate_correct")
    return (
      Object.keys(answer).length === 2 &&
      !!content.segments?.some((item) => item.id === answer.segment_id) &&
      !!content.corrections?.some((item) => item.id === answer.option_id)
    );
  return (
    Object.keys(answer).length === content.items?.length &&
    !!content.items?.every((item) =>
      content.categories?.some((category) => category.id === answer[item.id]),
    )
  );
}

export const draftPrefix = "question_draft:";
const key = (user: string, session: string, question: string) =>
  `${draftPrefix}${user}:${session}:${question}`;
export function clearQuestionDraft(user: string, session: string, question: string) {
  try {
    localStorage.removeItem(key(user, session, question));
  } catch {
    /* Storage can be unavailable. */
  }
}
export function saveQuestionDraft(
  user: string,
  session: string,
  question: string,
  value: QuestionAnswer,
) {
  try {
    localStorage.setItem(key(user, session, question), JSON.stringify(value));
  } catch {
    /* Keep editing in memory. */
  }
}
export function readQuestionDraft(
  user: string,
  session: string,
  question: string,
  type: QuestionType,
  content: QuestionContent,
): QuestionAnswer {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key(user, session, question)) ?? "null");
    if (
      type === "sequence" &&
      Array.isArray(value) &&
      value.every(
        (id) => typeof id === "string" && content.items?.some((item) => item.id === id),
      ) &&
      new Set(value).size === value.length
    )
      return value;
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const entries = Object.entries(value);
      if (
        type === "locate_correct" &&
        entries.every(
          ([k, v]) =>
            typeof v === "string" &&
            ((k === "segment_id" && content.segments?.some((item) => item.id === v)) ||
              (k === "option_id" && content.corrections?.some((item) => item.id === v))),
        )
      )
        return value as Record<string, string>;
      if (
        type === "classification" &&
        entries.every(
          ([k, v]) =>
            typeof v === "string" &&
            content.items?.some((item) => item.id === k) &&
            content.categories?.some((category) => category.id === v),
        )
      )
        return value as Record<string, string>;
    }
  } catch {
    /* Ignore invalid drafts. */
  }
  return type === "sequence" ? [] : {};
}
