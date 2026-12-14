import GuideHint from "@/components/onboarding/GuideHint";
import { completeGuide } from "@/stores/onboarding";
/**
 * QuestionFlipCard — 题目卡与知识卡是一张卡的两面 (3D 翻转)。
 *
 * 全库首个 3D transform, 两个关键配方:
 * 1. **settled 手法**: 翻转动画结束 (transitionend) 后移除全部 3D transform,
 *    当前面回归普通流内 DOM — 消除 WebView 3D 合成的文本发虚/滚动抖动/键盘
 *    布局异常, 交互期 (阅读、聊天、打字) 永远没有变换祖先。
 * 2. **base → rAF → target**: 从 settled 再次翻转时, 先以 no-transition 落好
 *    基准 transform 并强制回流, 下一帧才切目标面恢复 transition — 保证过渡
 *    从正确的起点起跑 (直接改 class 在部分 WebView 上不产生动画)。
 *
 * 交互约定:
 * - 知识卡左右滑均翻回题面, 由 QuestionPager 优先消费, 不触发翻页;
 * - 翻回题面前先 blur() 收起键盘;
 * - 卡面→题面 settled 后 fire-and-forget 重置服务端 engagement 计时
 *   (卡面学习时间不计入配速, Phase 4 后端端点, 404 静默);
 * - 卡面期间 Android 返回手势先翻回题面 (backIntercept 栈);
 * - prefers-reduced-motion: 直接换面无动画 (settled 常驻, 天然即 2D 降级形态)。
 *
 * 由 LearningSession 以 key={question_id} 挂载: 每道新题重挂载, 翻转态自然
 * 重置, 初始面 = 服务端 show_card_first (知识优先模式的 new/relearn 题)。
 */

import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { FC, ReactNode, Ref, TransitionEvent } from "react";
import type { QuestionSwipeHandle } from "./QuestionPager";
import type { Question } from "@/types/session";
import AlertDialog from "@/components/AlertDialog";
import KnowledgeCardFace from "@/components/learning/KnowledgeCardFace";
import { observeQuestion, resetQuestionTimer } from "@/services/session";
import { useKnowledgeCardStore } from "@/stores/knowledgeCard";
import { haptics } from "@/utils/haptics";
import { useToastStore } from "@/stores/toast";
import { onBackPress } from "@/utils/backIntercept";

type Face = "question" | "card";
type Phase = "settled" | "base" | "animating";

/** transitionend 丢失时的兜底 (略大于 CSS 的 0.48s) */
const FLIP_FALLBACK_MS = 620;

const prefersReducedMotion = () =>
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

interface Props {
  question: Question;
  sessionId: string;
  /** 题面内容 (.question-scroll 整块, 样式与行为原样保留) */
  front: ReactNode;
  /** grading 过渡期禁翻并隐藏底部按钮区 (行为对齐旧版: "不知道"仅 answering 态渲染) */
  locked?: boolean;
  /** 已作答时保留入口, 不再上报答题观察或重置配速计时。 */
  answered?: boolean;
  delivered?: boolean;
  active?: boolean;
  disabled?: boolean;
  swipeRef?: Ref<QuestionSwipeHandle>;
  onQuestionSwipe: QuestionSwipeHandle["getSwipeHandler"];
}

const QuestionFlipCard: FC<Props> = ({
  question,
  sessionId,
  front,
  locked = false,
  answered = false,
  delivered = true,
  active = true,
  disabled = false,
  swipeRef,
  onQuestionSwipe,
}) => {
  // 初始面 = 服务端 show_card_first (知识优先模式的日常 new/relearn 题)
  const [face, setFace] = useState<Face>(
    !answered && question.show_card_first ? "card" : "question",
  );
  const [phase, setPhase] = useState<Phase>("settled");
  const [confirmClear, setConfirmClear] = useState(false);
  const [wasActive, setWasActive] = useState(active);
  // 已答题作为相邻页保留挂载: 离开知识卡后, 回看时先呈现结果面。
  if (wasActive !== active) {
    setWasActive(active);
    if (!active && answered) {
      setFace("question");
      setPhase("settled");
      setConfirmClear(false);
    }
  }
  // 底栏保留内容切换; 卡面有消息时在右侧提供清空对话。
  const hasChat = useKnowledgeCardStore(
    (s) => (s.byKp[question.kp_id]?.bundle?.conversation?.messages.length ?? 0) > 0,
  );
  const clearChat = useKnowledgeCardStore((s) => s.clearChat);
  const cardStatus = useKnowledgeCardStore((s) => s.byKp[question.kp_id]?.bundle?.status);
  const needsGeneration = cardStatus === "not_generated";

  useEffect(() => {
    if (!answered && delivered && active && question.show_card_first) {
      void useKnowledgeCardStore.getState().openCard(question.kp_id);
    }
  }, [answered, delivered, active, question.kp_id, question.show_card_first]);

  useEffect(() => {
    if (answered || !delivered || !active) return;
    let mounted = true;
    void observeQuestion(sessionId, question.question_id, false).catch(() => {
      if (mounted) useToastStore.getState().showToast("学习记录暂未同步，提交时会重试");
    });
    return () => {
      mounted = false;
    };
  }, [sessionId, question.question_id, question.show_card_first, delivered, active, answered]);

  useEffect(() => {
    if (answered || !delivered || !active || face !== "card" || cardStatus !== "ready") return;
    void observeQuestion(sessionId, question.question_id, true).catch(() => {});
  }, [sessionId, question.question_id, delivered, active, answered, face, cardStatus]);

  const cardRef = useRef<HTMLDivElement>(null);
  const pendingFace = useRef<Face>(face);
  const fallbackTimer = useRef<number | null>(null);
  const resetTimerPending = useRef(false);
  // 供事件回调 (点击/transitionend/返回手势/兜底 timer) 读取最新状态;
  // 按 react-hooks/refs 规约在 effect 内同步 (离散事件必然在 commit 之后触发)
  const faceRef = useRef(face);
  const phaseRef = useRef(phase);
  useEffect(() => {
    faceRef.current = face;
    phaseRef.current = phase;
  }, [face, phase]);

  useEffect(
    () => () => {
      if (fallbackTimer.current) window.clearTimeout(fallbackTimer.current);
    },
    [],
  );

  const finishFlip = useCallback(() => {
    if (fallbackTimer.current) {
      window.clearTimeout(fallbackTimer.current);
      fallbackTimer.current = null;
    }
    if (phaseRef.current !== "animating") return;
    setPhase("settled");
    if (resetTimerPending.current) {
      resetTimerPending.current = false;
      // 卡面停留不计配速: 重置服务端 engagement 计时起点 (尽力而为, 失败静默)
      resetQuestionTimer(sessionId).catch(() => {});
    }
  }, [sessionId]);

  const flipTo = useCallback(
    (next: Face) => {
      if (locked || disabled || !active) return;
      if (phaseRef.current !== "settled" || next === faceRef.current) return;
      // 先收键盘: 变换祖先内软键盘 resize 是 WebView 布局异常的主要来源
      (document.activeElement as HTMLElement | null)?.blur?.();
      if (next === "card" && needsGeneration) {
        void useKnowledgeCardStore.getState().openCard(question.kp_id);
      }
      completeGuide(next === "card" ? "show-card" : "return-question");
      haptics.light();
      resetTimerPending.current = next === "question" && !answered;
      if (prefersReducedMotion()) {
        setFace(next);
        if (resetTimerPending.current) {
          resetTimerPending.current = false;
          resetQuestionTimer(sessionId).catch(() => {});
        }
        return;
      }
      pendingFace.current = next;
      setPhase("base");
    },
    [sessionId, question.kp_id, needsGeneration, locked, disabled, active, answered],
  );

  useImperativeHandle(swipeRef, () => ({
    getSwipeHandler: (direction) => {
      if (locked || disabled || !active || confirmClear || phase !== "settled") return () => {};
      if (face === "card") return () => flipTo("question");
      return onQuestionSwipe(direction);
    },
  }));

  // base 帧: no-transition 落基准 transform → 强制回流 → 下一帧切目标面开跑
  useLayoutEffect(() => {
    if (phase !== "base") return;
    const el = cardRef.current;
    if (!el) {
      setPhase("settled");
      return;
    }
    void el.offsetHeight;
    const raf = requestAnimationFrame(() => {
      setFace(pendingFace.current);
      setPhase("animating");
      fallbackTimer.current = window.setTimeout(finishFlip, FLIP_FALLBACK_MS);
    });
    return () => cancelAnimationFrame(raf);
  }, [phase, finishFlip]);

  const handleTransitionEnd = (e: TransitionEvent<HTMLDivElement>) => {
    // 只认卡片本体的 transform 过渡 (子元素 transition 会冒泡上来)
    if (e.target !== cardRef.current || e.propertyName !== "transform") return;
    finishFlip();
  };

  // 卡面期间的 Android 返回手势: 先翻回题面, 再退会话
  useEffect(() => {
    if (face !== "card" || locked || !active) return;
    return onBackPress(() => {
      flipTo("question");
      return true;
    });
  }, [face, locked, active, flipTo]);

  const cardClass = [
    "flip-card",
    face === "card" ? "flipped" : "",
    phase === "settled" ? "flip-settled" : "",
    phase === "base" ? "no-transition" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className="flip-layout" data-guide-busy={locked || phase !== "settled" || confirmClear}>
      <div className="flip-scene">
        <div ref={cardRef} className={cardClass} onTransitionEnd={handleTransitionEnd}>
          <div className="flip-face flip-front">{front}</div>
          <div className="flip-face flip-back">
            <KnowledgeCardFace
              kpId={question.kp_id}
              kpTitle={question.kp_title}
              active={active && face === "card"}
            />
          </div>
        </div>
      </div>
      {/* 统一底栏: 场景外不随卡翻转; 两面几何同构 — 左槽翻转 pill (同样式同位),
          右槽卡面对话清空动作。grading(locked) 时整体隐藏。 */}
      {face === "card" || !locked ? (
        <div className="flip-bottom">
          <GuideHint
            id={face === "card" ? "return-question" : "show-card"}
            priority={20}
            title={face === "card" ? "回到题目" : "知识卡"}
            target='[data-guide="flip-card"]'
            enabled={
              active && !answered && !disabled && !locked && phase === "settled" && !confirmClear
            }
          >
            {face === "card"
              ? "看完讲解，点这里继续作答。"
              : "概念不熟悉时，先看讲解，再回来练习。"}
            <br />
            查看知识卡后，本题会作为辅助练习记录。
          </GuideHint>
          {face === "card" ? (
            <>
              <button
                type="button"
                data-guide="flip-card"
                className="btn-show-card"
                onClick={() => flipTo("question")}
                aria-label={answered ? "返回解析" : "回到题目"}
              >
                <svg
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M19 12H5" />
                  <polyline points="12 19 5 12 12 5" />
                </svg>
                {answered ? "返回解析" : "回到题目"}
              </button>
              {hasChat && (
                <button type="button" className="btn-give-up" onClick={() => setConfirmClear(true)}>
                  清空对话
                </button>
              )}
            </>
          ) : (
            <>
              <button
                type="button"
                data-guide="flip-card"
                className="btn-show-card"
                onClick={() => flipTo("card")}
                aria-label="翻到知识卡"
              >
                <svg
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
                  <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
                </svg>
                知识卡
              </button>
            </>
          )}
        </div>
      ) : null}
      <AlertDialog
        open={confirmClear}
        title="清空对话"
        description="清空后, 这些对话记录将不再显示;已沉淀的学习记录会保留, 不受影响。"
        confirmText="清空"
        cancelText="取消"
        variant="danger"
        onConfirm={() => {
          setConfirmClear(false);
          void clearChat(question.kp_id);
        }}
        onCancel={() => setConfirmClear(false)}
      />
    </div>
  );
};

export default QuestionFlipCard;
