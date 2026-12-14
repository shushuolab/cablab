/**
 * 快捷建议 chips — 输入框上方的上下文相关建议(功能曝光的主要手段)。
 *
 * 按草稿状态提供示范话术；学习安排使用对话中的选择卡，不重复提供快捷入口。
 */

import type { FC } from "react";

import type { GuidedDraft } from "@/types/guidedOutline";

interface Chip {
  label: string;
}

interface Props {
  draft: GuidedDraft;
  mode?: "create" | "edit";
  disabled: boolean;
  onSend: (text: string) => void;
}

function deriveChips(draft: GuidedDraft): Chip[] {
  const chips: Chip[] = [];
  if (
    draft.generation_status === "completed" &&
    (!draft.daily_minutes || !draft.initial_question_count)
  )
    return chips;

  if (!draft.domain) {
    chips.push({ label: "有什么热门主题推荐？" }, { label: "我想学手冲咖啡" });
  } else if (!draft.depth_type) {
    if (draft.depth_options_status === "ready") {
      chips.push({ label: "帮我选一个" }, { label: "这几档有什么区别？" });
    } else if (draft.depth_options_status === "generating") {
      chips.push({ label: "我现在完全零基础" });
    }
  }

  if (draft.generation_status === "generating" || draft.generation_status === "revising") {
    chips.push({ label: "大概需要多久？" });
  }

  if (draft.generation_status === "completed") {
    chips.push({ label: "帮我调整章节" }, { label: "整体不错, 下一步" });
    if (draft.daily_minutes !== null) chips.push({ label: "我想调整每日学习时长" });
  }

  if (draft.generation_status === "completed" && !draft.preferences_acknowledged) {
    chips.push({ label: "说说我的学习偏好" });
  }

  return chips;
}

const SuggestionChips: FC<Props> = ({ draft, mode = "create", disabled, onSend }) => {
  const chips: Chip[] =
    mode === "edit"
      ? [
          { label: "帮我调整知识点" },
          { label: "我想调整每日学习时长" },
          { label: "查看我的学习偏好" },
          { label: "我想修改学习偏好" },
        ]
      : deriveChips(draft);
  if (chips.length === 0) return null;
  return (
    <div className="go-chips-bar">
      {chips.map((chip) => (
        <button
          key={chip.label}
          type="button"
          className="topic-chip go-chip"
          disabled={disabled}
          onClick={() => onSend(chip.label)}
        >
          {chip.label}
        </button>
      ))}
    </div>
  );
};

export default SuggestionChips;
