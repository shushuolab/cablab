import { useRef, useState } from "react";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import Spinner from "@/components/Spinner";
import { useAutoSaveSetting } from "@/hooks/useAutoSaveSetting";
import type { LearningPreferences } from "@/types/guidedOutline";

interface Props {
  preferences: LearningPreferences;
  disabled: boolean;
  compact?: boolean;
  storageKey?: string;
  onSave: (prefs: LearningPreferences) => Promise<void>;
}
function validate(prefs: LearningPreferences) {
  if (prefs.style_tags.length > 5) return "最多添加5个偏好";
  if (prefs.style_tags.some((tag) => tag.length > 16)) return "每个偏好最多16字";
  if (prefs.general_notes.length > 5) return "最多填写6条要求";
  if ([prefs.style_note ?? "", ...prefs.general_notes].some((line) => line.length > 200))
    return "每条要求最多200字";
  return null;
}
const textOf = (prefs: LearningPreferences) =>
  [prefs.style_note, ...prefs.general_notes].filter(Boolean).join("\n");

export default function PreferencesEditor({
  preferences,
  disabled,
  onSave,
  compact = false,
  storageKey,
}: Props) {
  const [opened, setOpened] = useState(!compact);
  const composing = useRef(false);
  const [textFocused, setTextFocused] = useState(false);
  const [tag, setTag] = useState("");
  const [tagError, setTagError] = useState("");
  const save = useAutoSaveSetting({ value: preferences, onSave, validate, storageKey });
  const [text, setText] = useState(() => textOf(save.value));
  const [textSource, setTextSource] = useState(save.value);
  if (save.value !== textSource) {
    setTextSource(save.value);
    if (!save.dirty && !textFocused) setText(textOf(save.value));
  }
  const changeText = (value: string) => {
    setText(value);
    const lines = value
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
    const withStyle = !!save.value.style_note || lines.length > 5;
    save.change({
      ...save.value,
      style_note: withStyle ? (lines[0] ?? null) : null,
      general_notes: withStyle ? lines.slice(1) : lines,
    });
  };
  const addTag = () => {
    const next = tag.trim();
    if (!next) return;
    if (next.length > 16) {
      setTagError("最多16字");
      return;
    }
    if (save.value.style_tags.includes(next)) {
      setTag("");
      return;
    }
    if (save.value.style_tags.length >= 5) {
      setTagError("最多添加5个偏好");
      return;
    }
    setTag("");
    setTagError("");
    save.change({ ...save.value, style_tags: [...save.value.style_tags, next] }, 0);
  };
  if (!opened)
    return (
      <div className="go-prefs-editor">
        <div className="go-preference-tags">
          {preferences.style_tags.map((item) => (
            <span className="go-preference-tag" key={item}>
              {item}
            </span>
          ))}
        </div>
        {[preferences.style_note, ...preferences.general_notes].filter(Boolean).map((item, i) => (
          <p className="go-prefs-note-line" key={i}>
            {item}
          </p>
        ))}
        <PressButton className="go-retry-btn" disabled={disabled} onClick={() => setOpened(true)}>
          修改偏好
        </PressButton>
      </div>
    );
  return (
    <div className="go-prefs-editor" aria-busy={save.status === "saving"}>
      <div className="go-preference-tags">
        {save.value.style_tags.map((item) => (
          <PressButton
            key={item}
            className="go-preference-tag"
            aria-label={`移除${item}`}
            disabled={disabled}
            onClick={() =>
              save.change(
                {
                  ...save.value,
                  style_tags: save.value.style_tags.filter((value) => value !== item),
                },
                0,
              )
            }
          >
            {item}
            <UIIcon name="close" width="14" height="14" />
          </PressButton>
        ))}
        {save.status === "saving" && (
          <span className="go-setting-progress" role="status" aria-label="正在更新偏好">
            <Spinner size="xs" />
          </span>
        )}
      </div>
      <div className="go-add-preference">
        <input
          value={tag}
          aria-label="添加偏好"
          placeholder="添加偏好"
          disabled={disabled}
          onChange={(e) => {
            setTag(e.target.value);
            setTagError("");
          }}
          onBlur={addTag}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault();
              addTag();
            }
          }}
        />
        {tag.trim() && (
          <PressButton
            aria-label="添加偏好"
            className="go-add-preference-button"
            disabled={disabled}
            onClick={addTag}
          >
            <UIIcon name="plus" width="18" height="18" />
          </PressButton>
        )}
      </div>
      <textarea
        className="go-prefs-input"
        value={text}
        rows={3}
        aria-label="补充要求"
        placeholder="补充要求"
        disabled={disabled}
        onChange={(e) => {
          if (composing.current) setText(e.target.value);
          else changeText(e.target.value);
        }}
        onCompositionStart={() => {
          composing.current = true;
          save.pause();
        }}
        onCompositionEnd={(e) => {
          composing.current = false;
          changeText(e.currentTarget.value);
        }}
        onFocus={() => setTextFocused(true)}
        onBlur={() => {
          setTextFocused(false);
          void save.flush();
        }}
      />
      {(tagError || save.error) && (
        <div className="go-setting-error" role="alert">
          <span>{tagError || save.error}</span>
          {!tagError && !validate(save.value) && (
            <PressButton
              className="go-retry-btn"
              disabled={disabled}
              onClick={() => void save.flush()}
            >
              重试
            </PressButton>
          )}
        </div>
      )}
    </div>
  );
}
