import PressButton from "@/components/ui/PressButton";
import { useEffect, useLayoutEffect, useRef, useState, type FC } from "react";
import type { KpMastery } from "@/types/mastery";
import { onBackPress } from "@/utils/backIntercept";
import ForgettingCurve from "./ForgettingCurve";
import PendingMasteryInfo from "./PendingMasteryInfo";
import MasteryHelpSheet from "./MasteryHelpSheet";
import { memoryColor } from "@/utils/memory";
import { forecastText, masteryNumber } from "@/utils/masteryForecast";

const KpSheet: FC<{
  kp: KpMastery;
  evaluatedAt: string;
  onClose: () => void;
  onPractice: (kp: KpMastery) => void;
  starting?: boolean;
  forecastAvailable?: boolean;
  practiceAllowed?: boolean;
  practiceLabel?: string;
}> = ({
  kp,
  evaluatedAt,
  onClose,
  onPractice,
  starting = false,
  forecastAvailable = true,
  practiceAllowed = true,
  practiceLabel = "针对练习",
}) => {
  const [helpOpen, setHelpOpen] = useState(false);
  const attemptsRef = useRef<HTMLDivElement>(null);
  const [historyOverflow, setHistoryOverflow] = useState(false);
  const recentAttempts = kp.recent_attempts.slice(-10);
  const historyVersion = recentAttempts.map((attempt) => attempt.at).join("|");
  useLayoutEffect(() => {
    const el = attemptsRef.current;
    if (!el) return;
    const update = () => {
      setHistoryOverflow(el.scrollWidth > el.clientWidth + 1);
      // 时间从左到右，窄屏初始展示最新记录；向右滑可看较早记录。
      el.scrollLeft = el.scrollWidth;
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [kp.id, historyVersion]);
  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);
  useEffect(
    () =>
      onBackPress(() => {
        onClose();
        return true;
      }),
    [onClose],
  );
  const date = kp.next_review_at
    ? new Date(kp.next_review_at).toLocaleDateString("zh-CN", {
        month: "short",
        day: "numeric",
        timeZone: "Asia/Shanghai",
      })
    : "待安排";
  return (
    <>
      <div className="ms-sheet-overlay" onClick={onClose} role="presentation">
        <div
          className="ms-sheet memory-sheet"
          onClick={(e) => e.stopPropagation()}
          role="dialog"
          aria-modal="true"
          aria-label={kp.title}
        >
          <div className="ms-sheet-handle" aria-hidden="true" />
          <div className="ms-sheet-head">
            <div className="ms-sheet-titles">
              <h3 className="ms-sheet-title">{kp.title}</h3>
              <span className="ms-sheet-domain">{kp.domain}</span>
            </div>
            <PressButton
              type="button"
              className="ms-sheet-close"
              onClick={() => setHelpOpen(true)}
              aria-label="记忆数据说明"
            >
              ?
            </PressButton>
            <PressButton
              type="button"
              className="ms-sheet-close"
              onClick={onClose}
              aria-label="关闭"
            >
              ✕
            </PressButton>
          </div>
          <div className="ms-sheet-body">
            <div className="memory-summary">
              <div>
                <span className="memory-eyebrow">当前掌握度</span>
                <div
                  className="memory-number"
                  style={{ color: kp.assessment_available ? memoryColor(kp.strength) : undefined }}
                >
                  {kp.assessment_available ? masteryNumber(kp.strength) : "0"}
                  <small>%</small>
                  {!kp.assessment_available && <PendingMasteryInfo />}
                </div>
              </div>
              <div className="memory-summary-side">
                <span className="memory-stage">{kp.stage_label}</span>
                <span className={`memory-review-date${kp.state === "fading" ? " is-overdue" : ""}`}>
                  <svg
                    viewBox="0 0 20 20"
                    width="13"
                    height="13"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    aria-hidden="true"
                  >
                    <rect x="3" y="4" width="14" height="13" rx="3" />
                    <path d="M6 2v4m8-4v4M3 9h14" />
                  </svg>
                  {kp.state === "fading"
                    ? "待复习"
                    : kp.state === "due"
                      ? "今天复习"
                      : `${date}复习`}
                </span>
              </div>
            </div>
            <ForgettingCurve
              points={kp.curve}
              preliminary={kp.curve_preliminary}
              nextReviewAt={kp.next_review_at}
              evaluatedAt={evaluatedAt}
            />
            {kp.recent_attempts.length > 0 && (
              <section className="memory-history">
                <div className="memory-section-head">
                  <h4>最近练习</h4>
                  <span className="memory-history-count">
                    近 {recentAttempts.length} 次{historyOverflow && " · 左右滑动"}
                  </span>
                </div>
                <div
                  ref={attemptsRef}
                  className="memory-attempts"
                  role="list"
                  aria-label="最近练习记录，按时间从左到右排列"
                  tabIndex={historyOverflow ? 0 : undefined}
                >
                  {recentAttempts.map((attempt, i) => {
                    const assisted = attempt.kind !== "reference";
                    const label = assisted ? "学习练习" : attempt.correct ? "答对" : "答错";
                    return (
                      <span
                        className="memory-attempt"
                        role="listitem"
                        key={`${attempt.at}-${i}`}
                        aria-label={`${new Date(attempt.at).toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" })} ${label}`}
                      >
                        <span
                          className={`memory-attempt-dot ${assisted ? "is-practice" : attempt.correct ? "is-correct" : "is-wrong"}`}
                        >
                          <svg
                            viewBox="0 0 20 20"
                            width="14"
                            height="14"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            aria-hidden="true"
                          >
                            {assisted ? (
                              <>
                                <path d="M3 4h5l2 2 2-2h5v12h-5l-2 1-2-1H3z" />
                                <path d="M10 6v11" />
                              </>
                            ) : attempt.correct ? (
                              <path d="m5 10 3 3 7-7" />
                            ) : (
                              <path d="m6 6 8 8m0-8-8 8" />
                            )}
                          </svg>
                        </span>
                        <small>
                          {new Date(attempt.at).toLocaleDateString("zh-CN", {
                            timeZone: "Asia/Shanghai",
                            month: "numeric",
                            day: "numeric",
                          })}
                        </small>
                      </span>
                    );
                  })}
                </div>
              </section>
            )}
          </div>
          <div className="ms-sheet-actions">
            {forecastAvailable && kp.forecast && (
              <p className="mg-sheet-forecast">{forecastText(kp.forecast)}</p>
            )}
            <PressButton
              type="button"
              className="ms-sheet-btn ms-sheet-btn-primary"
              onClick={() => onPractice(kp)}
              disabled={starting || !practiceAllowed}
            >
              {starting ? "正在准备…" : !practiceAllowed ? "目标已暂停" : practiceLabel}
            </PressButton>
          </div>
        </div>
      </div>
      {helpOpen && <MasteryHelpSheet onClose={() => setHelpOpen(false)} />}
    </>
  );
};

export default KpSheet;
