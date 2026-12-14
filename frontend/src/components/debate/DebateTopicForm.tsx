import PressButton from "@/components/ui/PressButton";
import DebateTextarea from "./DebateTextarea";

export type TopicMode = "ai" | "custom";

export function DebateModeSwitch({
  mode,
  onChange,
  disabled = false,
}: {
  mode: TopicMode;
  onChange: (mode: TopicMode) => void;
  disabled?: boolean;
}) {
  return (
    <div className="debate-mode-switch" role="group" aria-label="出题方式">
      {(["ai", "custom"] as const).map((value) => (
        <PressButton
          key={value}
          aria-pressed={mode === value}
          disabled={disabled}
          onClick={() => {
            if (value !== mode) onChange(value);
          }}
        >
          {value === "ai" ? "AI 出题" : "自己出题"}
        </PressButton>
      ))}
    </div>
  );
}

export default function DebateTopicForm({
  value,
  onChange,
  onSubmit,
  pending,
  submitDisabled = false,
  submitLabel,
  reason,
  suggestion,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  pending: boolean;
  submitDisabled?: boolean;
  submitLabel?: string;
  reason?: string;
  suggestion?: string;
}) {
  return (
    <form
      className="debate-topic-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (value.trim() && !pending && !submitDisabled) onSubmit();
      }}
    >
      <label className="debate-form-heading" htmlFor="custom-debate-title">
        填写辩题
      </label>
      <p className="debate-form-hint">写下一个双方都能论证的问题。</p>
      <div className="debate-title-field">
        <DebateTextarea
          id="custom-debate-title"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          placeholder="例如：新项目应优先交付速度，还是长期扩展性？"
          maxLength={48}
          rows={4}
          disabled={pending}
        />
        <span aria-hidden="true">{value.length}/48</span>
      </div>
      {reason ? (
        <div className="debate-topic-feedback" role="status">
          <h3>
            <span className="debate-feedback-icon" aria-hidden="true">
              i
            </span>
            这个题目暂不适合辩论
          </h3>
          <p>{reason}</p>
          {suggestion && (
            <>
              <small>可以改成</small>
              <p className="debate-topic-suggestion">{suggestion}</p>
              <PressButton
                className="debate-secondary"
                disabled={pending}
                onClick={() => onChange(suggestion)}
              >
                采用建议
              </PressButton>
            </>
          )}
        </div>
      ) : (
        <p className="debate-form-hint">AI 将校验可辩性，并补充场景与讨论边界。</p>
      )}
      <PressButton
        type="submit"
        className="debate-primary"
        disabled={pending || submitDisabled || !value.trim()}
      >
        {pending ? "正在提交…" : (submitLabel ?? (reason ? "重新校验" : "校验并完善"))}
      </PressButton>
    </form>
  );
}
