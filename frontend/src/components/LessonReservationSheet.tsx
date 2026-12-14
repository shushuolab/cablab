import { createUuid } from "@/utils/uuid";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useIsMounted } from "@/hooks/useIsMounted";
import "@/styles/lesson-visual.css";
import type { KnowledgePoint, Outline } from "@/types/outline";
import { startPreparation, type PrepareLessonResponse } from "@/services/easyLesson";
import { AppError } from "@/services/api";
import {
  createReservation,
  createReservationFromSession,
  DURATION_OPTIONS,
  formatReservationTime,
  reservationLeadMinutes,
} from "@/services/lessonReservation";
import type { Reservation } from "@/services/lessonReservation";
import { scheduleReservationNotification } from "@/services/notifications";
import { useToastStore } from "@/stores/toast";
import PressButton from "./ui/PressButton";
import BottomSheet from "./ui/BottomSheet";
import TimePickerSheet from "./ui/TimePickerSheet";
import TextEditorSheet from "./ui/TextEditorSheet";
import UIIcon from "./ui/UIIcon";
import StateView from "./ui/StateView";
import LessonReminderPermission from "./LessonReminderPermission";

export type LessonReservationSource =
  | { kind: "kps"; kps: KnowledgePoint[]; outline: Outline; reservation?: Reservation }
  | { kind: "session"; sessionId: string };
interface Props {
  source: LessonReservationSource;
  realtime?: boolean;
  onPrepared?: (result: PrepareLessonResponse) => void;
  onChangeKp?: () => void;
  onSaved?: () => void;
  contentPending?: boolean;
  contentError?: boolean;
  onRetryContent?: () => void;
  onCreated: () => void;
  onClose: () => void;
}
const MAX_DAYS = 7;
const pad = (value: number) => String(value).padStart(2, "0");
const dateString = (date: Date) =>
  `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
const timeString = (date: Date) => `${pad(date.getHours())}:${pad(date.getMinutes())}`;

export default function LessonReservationSheet({
  source,
  realtime = false,
  onPrepared,
  onChangeKp,
  onSaved,
  onCreated,
  onClose,
  contentPending = false,
  contentError = false,
  onRetryContent,
}: Props) {
  const navigate = useNavigate();
  const mounted = useIsMounted();
  const showToast = useToastStore((state) => state.showToast);
  const durationOptions = DURATION_OPTIONS;
  const maxDuration = durationOptions[durationOptions.length - 1]!;
  const preset = source.kind === "kps" ? source.reservation : undefined;
  const [openedAt] = useState(Date.now);
  const [now, setNow] = useState(Date.now);
  const [presentationMode, setPresentationMode] = useState<"audio" | "illustrated">(
    preset?.presentation_mode ?? "audio",
  );
  const [duration, setDuration] = useState(Math.min(preset?.duration_minutes ?? 5, maxDuration));
  const creationRequest = useRef<{ key: string; id: string } | null>(null);
  const minimumLead = reservationLeadMinutes(duration, presentationMode);
  const [scheduledAt, setScheduledAt] = useState(
    () =>
      new Date(Math.ceil((Date.now() + Math.max(30, minimumLead + 1) * 60000) / 300000) * 300000),
  );
  const scheduledAtRef = useRef(scheduledAt);
  const [requirements, setRequirements] = useState(preset?.requirements ?? "");
  const [detail, setDetail] = useState<"time" | "preference" | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const submitLock = useRef(false);
  const [inlineError, setInlineError] = useState<{ reason: string; suggestion: string } | null>(
    null,
  );
  const [success, setSuccess] = useState<{
    title: string;
    time: string;
    duration: number;
    reason?: string;
  } | null>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 15000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    if (inlineError) errorRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [inlineError]);
  const maximum = new Date(openedAt + MAX_DAYS * 86400000);
  const timeValid =
    realtime || (scheduledAt.getTime() >= now + minimumLead * 60000 && scheduledAt <= maximum);
  const hasContent = source.kind !== "kps" || source.kps.length > 0;
  const selectScheduledAt = (date: Date) => {
    scheduledAtRef.current = date;
    setScheduledAt(date);
  };
  const changeSettings = (
    nextDuration: number,
    nextMode: "audio" | "illustrated",
    current: number,
  ) => {
    const lead = reservationLeadMinutes(nextDuration, nextMode);
    if (!realtime && scheduledAtRef.current.getTime() < current + lead * 60000) {
      // 留一分钟操作余量；已选的较晚时间保留，快速切换也不覆盖为更早时间。
      selectScheduledAt(new Date(Math.ceil((current + (lead + 1) * 60000) / 60000) * 60000));
      showToast(`已调整收听时间，需预留 ${lead} 分钟备课`);
    }
    setNow(current);
    setDuration(nextDuration);
    setPresentationMode(nextMode);
  };
  const close = () => {
    if (!submitting) {
      if (success) onCreated();
      else onClose();
    }
  };
  const dates = Array.from({ length: MAX_DAYS + 1 }, (_, index) => {
    const day = new Date(now);
    day.setDate(day.getDate() + index);
    return {
      value: dateString(day),
      label:
        index === 0 ? "今天" : index === 1 ? "明天" : `${day.getMonth() + 1}月${day.getDate()}日`,
    };
  });
  const title =
    source.kind === "session" ? "本次学习巩固课堂" : source.kps.map((kp) => kp.title).join("、");
  const submit = async () => {
    if (submitLock.current || !hasContent || contentPending || contentError) return;
    if (!timeValid || (!realtime && scheduledAt.getTime() < Date.now() + minimumLead * 60000)) {
      setNow(Date.now());
      setDetail("time");
      return;
    }
    const intentKey = JSON.stringify({
      source,
      realtime,
      duration,
      presentationMode,
      requirements,
      scheduledAt: realtime ? null : scheduledAt.toISOString(),
    });
    if (creationRequest.current?.key !== intentKey) {
      creationRequest.current = { key: intentKey, id: createUuid() };
    }
    const requestId = creationRequest.current.id;
    submitLock.current = true;
    setSubmitting(true);
    setInlineError(null);
    try {
      if (realtime && source.kind === "kps") {
        const result = await startPreparation(
          source.kps.map((kp) => kp.id),
          source.outline.id,
          {
            request_id: requestId,
            duration_minutes: duration,
            requirements: requirements.trim(),
          },
        );
        if (mounted.current) onPrepared?.(result);
        return;
      }
      const settings = {
        request_id: requestId,
        presentation_mode: presentationMode,
        scheduled_at: scheduledAt.toISOString(),
        duration_minutes: duration,
        requirements: requirements.trim(),
      };
      const created =
        source.kind === "kps"
          ? await createReservation({
              ...settings,
              kp_ids: source.kps.map((kp) => kp.id),
              outline_id: source.outline.id,
            })
          : await createReservationFromSession({ ...settings, session_id: source.sessionId });
      void scheduleReservationNotification({
        id: created.id,
        kp_title: created.kp_title,
        kp_titles: created.kp_titles,
        scheduled_at: created.scheduled_at,
      });
      if (!mounted.current) return;
      setSuccess({
        title,
        time: formatReservationTime(scheduledAt.toISOString()),
        duration,
        reason: created.selection_reason ?? undefined,
      });
      onSaved?.();
    } catch (error) {
      if (!mounted.current) return;
      if (
        error instanceof AppError &&
        error.status === 400 &&
        error.data?.code === "LESSON_REQUIREMENT_INVALID"
      ) {
        setInlineError({
          reason: error.detail,
          suggestion: typeof error.data.suggestion === "string" ? error.data.suggestion : "",
        });
      } else
        showToast(
          error instanceof AppError
            ? error.detail
            : realtime
              ? "课堂准备失败，请重试"
              : "预约失败，请重试",
        );
    } finally {
      submitLock.current = false;
      if (mounted.current) setSubmitting(false);
    }
  };
  return (
    <>
      <BottomSheet
        title={
          realtime
            ? "即时课堂"
            : success
              ? "预约成功"
              : source.kind === "session"
                ? "预约巩固课堂"
                : "预约课堂"
        }
        presentation="page"
        pending={submitting}
        onClose={close}
        className={`sound-sheet sound-booking${success ? "" : " sound-booking--form"}`}
        footer={
          success ? (
            <>
              <PressButton
                className="sound-primary"
                onClick={() => {
                  onCreated();
                  if (source.kind === "session") navigate("/scenes/lessons");
                }}
              >
                完成
              </PressButton>
              <PressButton
                className="ui-text-button sound-success-view"
                onClick={() => {
                  onCreated();
                  navigate("/scenes/lessons/library?tab=reservations");
                }}
              >
                查看预约
              </PressButton>
            </>
          ) : (
            <>
              <PressButton
                type="button"
                className="sound-primary"
                disabled={!hasContent || !timeValid || submitting || contentPending || contentError}
                onClick={() => void submit()}
              >
                {submitting
                  ? realtime
                    ? "正在启动…"
                    : "保存中…"
                  : realtime
                    ? "开始准备课堂"
                    : "确认预约"}
              </PressButton>
            </>
          )
        }
      >
        {success ? (
          <div className="sound-booking-success">
            <div className="sound-success-heading">
              <span className="sound-success-icon">
                <UIIcon name="check" width="28" height="28" />
              </span>
              <h2 className="sound-title">预约成功</h2>
              <p className="sound-description">课堂会提前准备，回来即可收听。</p>
            </div>
            <div className="sound-success-summary">
              <div className="sound-heading-row">
                <span className="sound-tag">单次预约</span>
                <span className="sound-meta">{success.duration} 分钟</span>
              </div>
              <strong className="sound-success-time">{success.time}</strong>
              <h3>{success.title}</h3>
              <p className="sound-description">{success.reason || "内容将提前准备"}</p>
            </div>
            <LessonReminderPermission alwaysVisible />
          </div>
        ) : contentPending || contentError ? (
          <StateView
            error={contentError}
            title={contentError ? "学习内容加载失败" : "正在加载学习内容"}
            action={
              contentError && onRetryContent ? (
                <PressButton type="button" className="sound-secondary" onClick={onRetryContent}>
                  重新加载
                </PressButton>
              ) : undefined
            }
          />
        ) : (
          <>
            {(realtime || source.kind === "session") && (
              <h2 className="sound-title">{realtime ? "即时生成" : "巩固课堂"}</h2>
            )}
            <PressButton
              type="button"
              className="sound-booking-content"
              disabled={submitting || source.kind === "session"}
              onClick={onChangeKp}
            >
              <span className="sound-heading-row">
                <span className="sound-meta">课堂内容</span>
                {source.kind !== "session" && (
                  <span className="sound-booking-change">{hasContent ? "更换" : "选择"}</span>
                )}
              </span>
              <strong title={title || "选择知识点"}>{title || "选择知识点"}</strong>
              <span className="sound-meta">
                {source.kind === "session"
                  ? "根据本次答题情况自动选择"
                  : hasContent
                    ? `已选 ${source.kps.length} 个知识点 · ${source.outline.domain}`
                    : "最多 10 个，同属一个学习目标"}
              </span>
            </PressButton>
            {!realtime && (
              <section className="sound-booking-section">
                <h3 className="sound-section-label">课堂形式</h3>
                <div className="lesson-format-options" role="group" aria-label="课堂形式">
                  {(
                    [
                      ["audio", "轻松听", "语音讲解 · 同步文稿", "headphones"],
                      ["illustrated", "画着讲", "动画图解 · 语音讲解", "pen"],
                    ] as const
                  ).map(([value, label, description, icon]) => (
                    <PressButton
                      key={value}
                      type="button"
                      aria-pressed={presentationMode === value}
                      disabled={submitting}
                      onClick={() => changeSettings(duration, value, Date.now())}
                    >
                      <UIIcon name={icon} />
                      <strong>{label}</strong>
                      <span className="lesson-format-description">
                        {description.split(" · ").map((line) => (
                          <span key={line}>{line}</span>
                        ))}
                      </span>
                      <span className="lesson-format-check" aria-hidden="true">
                        {presentationMode === value && (
                          <UIIcon name="check" width="12" height="12" />
                        )}
                      </span>
                    </PressButton>
                  ))}
                </div>
              </section>
            )}
            {!realtime && (
              <section className="sound-booking-section">
                <h3 className="sound-section-label">收听时间</h3>
                <PressButton
                  type="button"
                  className="sound-setting-row sound-time-row"
                  onClick={() => setDetail("time")}
                  disabled={submitting}
                >
                  <strong>{formatReservationTime(scheduledAt.toISOString())}</strong>
                  <span>
                    更改时间
                    <UIIcon name="next" width="14" height="14" />
                  </span>
                </PressButton>
                {!timeValid && (
                  <p className="sound-meta">请重新选择，至少提前 {minimumLead} 分钟预约</p>
                )}
              </section>
            )}
            <section className="sound-booking-section">
              <h3 className="sound-section-label">课堂时长{realtime && <span>分钟</span>}</h3>
              <div
                className={`sound-duration-options${realtime ? "" : " sound-duration-options--reservation"}`}
                role="group"
                aria-label="课堂时长"
              >
                {durationOptions.map((value) => (
                  <PressButton
                    type="button"
                    key={value}
                    aria-pressed={duration === value}
                    aria-label={`${value} 分钟`}
                    disabled={submitting}
                    onClick={() => changeSettings(value, presentationMode, Date.now())}
                  >
                    {value}
                    {!realtime && " 分钟"}
                  </PressButton>
                ))}
              </div>
            </section>
            <div className="sound-booking-section">
              <PressButton
                type="button"
                className="sound-setting-row"
                disabled={submitting}
                onClick={() => setDetail("preference")}
              >
                <span>内容偏好</span>
                <span>
                  {requirements ? "已填写" : "选填"}
                  <UIIcon name="next" width="14" height="14" />
                </span>
              </PressButton>
              {requirements && (
                <p className="sound-description sound-preference-preview" title={requirements}>
                  {requirements}
                </p>
              )}
            </div>
            {inlineError && (
              <div ref={errorRef} className="sound-error sound-booking-error" role="alert">
                <p>{inlineError.reason}</p>
                {inlineError.suggestion && <p>{inlineError.suggestion}</p>}
                <PressButton
                  type="button"
                  className="ui-text-button"
                  onClick={() => setDetail("preference")}
                >
                  修改内容偏好
                </PressButton>
              </div>
            )}
          </>
        )}
      </BottomSheet>
      {detail === "time" && (
        <TimePickerSheet
          title="选择收听时间"
          className="sound-sheet"
          time={timeString(scheduledAt)}
          date={dateString(scheduledAt)}
          dates={dates}
          minimumLeadMinutes={minimumLead}
          invalidMessage={`请选择 ${minimumLead} 分钟后至 7 天内的时间`}
          maximum={maximum}
          onClose={() => setDetail(null)}
          onConfirm={(time, date) => {
            if (date) selectScheduledAt(new Date(`${date}T${time}:00`));
            setDetail(null);
          }}
        />
      )}

      {detail === "preference" && (
        <TextEditorSheet
          title="内容偏好"
          className="sound-sheet"
          value={requirements}
          placeholder="例如：多讲实际案例"
          maxLength={100}
          onClose={() => setDetail(null)}
          onSave={(value) => {
            setRequirements(value);
            setInlineError(null);
            setDetail(null);
          }}
        />
      )}
    </>
  );
}
