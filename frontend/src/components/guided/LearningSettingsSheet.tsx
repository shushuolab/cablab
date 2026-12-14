import { useState } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import Spinner from "@/components/Spinner";
import { useAutoSaveSetting } from "@/hooks/useAutoSaveSetting";
import { goalMemoryKey } from "@/utils/goalConversationMemory";
import PreferencesEditor from "./PreferencesEditor";
import type { LearningPreferences } from "@/types/guidedOutline";

export default function LearningSettingsSheet({
  ownerId,
  minutes,
  preferences,
  busy,
  onMinutes,
  onPreferences,
  onRestart,
  onClose,
}: {
  ownerId: string;
  minutes: number | null;
  preferences: LearningPreferences;
  busy: boolean;
  onMinutes: (minutes: number) => Promise<boolean>;
  onPreferences: (preferences: LearningPreferences) => Promise<boolean>;
  onRestart?: () => void;
  onClose: () => void;
}) {
  const time = useAutoSaveSetting({
    value: minutes === null ? "" : String(minutes),
    onSave: async (value: string) => {
      if (!(await onMinutes(Number(value)))) throw new Error("时长未更新");
    },
    validate: (value: string) =>
      /^\d+$/.test(value) && Number(value) >= 5 && Number(value) <= 180 ? null : "请输入5–180分钟",
    storageKey: goalMemoryKey(ownerId, "minutes-edit"),
  });
  const [custom, setCustom] = useState(
    () => minutes !== null && ![15, 30, 45, 60].includes(minutes),
  );
  const chosen = Number(time.value);
  const valid = /^\d+$/.test(time.value) && chosen >= 5 && chosen <= 180;
  const close = () => {
    const input = document.activeElement;
    if (input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement) input.blur();
    onClose();
  };
  return (
    <BottomSheet title="学习设置" onClose={close}>
      <section className="go-setting-section">
        <h3>
          每日时长{" "}
          {time.status === "saving" && (
            <span role="status" aria-label="正在更新时长">
              <Spinner size="xs" />
            </span>
          )}
        </h3>
        <div className="go-setting-options">
          {[15, 30, 45, 60].map((value) => (
            <PressButton
              key={value}
              className="go-setting-option"
              aria-pressed={chosen === value}
              disabled={busy}
              onClick={() => {
                setCustom(false);
                time.change(String(value), 0);
              }}
            >
              {value}
              <span>分钟</span>
              {chosen === value && <UIIcon name="check" width="15" height="15" />}
            </PressButton>
          ))}
        </div>
        <div className="go-custom-time-row">
          <PressButton
            className="go-custom-time-label"
            aria-expanded={custom}
            disabled={busy}
            onClick={() => setCustom((open) => !open)}
          >
            自定义
            {!custom && <UIIcon name="next" width="16" height="16" />}
          </PressButton>
          {custom && (
            <label className="go-custom-time-input">
              <input
                aria-label="自定义时长"
                inputMode="numeric"
                value={time.value}
                disabled={busy}
                onChange={(e) => time.change(e.target.value)}
                onBlur={() => {
                  if (time.value) void time.flush();
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    if (time.value) void time.flush();
                    e.currentTarget.blur();
                  }
                }}
              />
              <span>分钟</span>
            </label>
          )}
        </div>
        {time.error && (
          <div className="go-setting-error" role="alert">
            <span>{time.error}</span>
            {valid && (
              <PressButton
                className="go-retry-btn"
                disabled={busy}
                onClick={() => void time.flush()}
              >
                重试
              </PressButton>
            )}
          </div>
        )}
      </section>
      <section className="go-setting-section">
        <h3>学习偏好</h3>
        <PreferencesEditor
          preferences={preferences}
          disabled={busy}
          storageKey={goalMemoryKey(ownerId, "preferences-edit")}
          onSave={async (prefs) => {
            if (!(await onPreferences(prefs))) throw new Error("偏好未更新");
          }}
        />
      </section>
      {onRestart && (
        <PressButton
          className="go-restart-option"
          disabled={busy || time.status === "saving"}
          onClick={onRestart}
        >
          重新开始
        </PressButton>
      )}
    </BottomSheet>
  );
}
