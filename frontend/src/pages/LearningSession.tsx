import { completeGuide } from "@/stores/onboarding";
import { useState, useEffect, useRef } from "react";
import type { FC } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useSessionStore } from "@/stores/session";
import SessionSummary from "@/components/learning/SessionSummary";
import SessionOverviewCard from "@/components/learning/SessionOverview";
import SessionTopBar, { SessionExitButton } from "@/components/learning/SessionTopBar";
import VerdictFlash from "@/components/learning/VerdictFlash";
import QuestionLoading, { QuestionSkeleton } from "@/components/learning/QuestionLoading";
import PageLoading from "@/components/PageLoading";
import { haptics } from "@/utils/haptics";
import SessionCard from "@/components/learning/SessionCard";
import QuestionPager from "@/components/learning/QuestionPager";
import type { QuestionSwipeHandle } from "@/components/learning/QuestionPager";
import AlertDialog from "@/components/AlertDialog";
import * as sessionApi from "@/services/session";
import { useKnowledgeCardStore } from "@/stores/knowledgeCard";

/** 连击达到该值时给一次里程碑触觉 (火苗同时进入 hot 态) */
const STREAK_MILESTONE = 5;

const LearningSession: FC = () => {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const planId = params.get("plan_id") || "";
  const sessionIdParam = params.get("session_id") || "";
  const autoStart = params.get("auto_start") === "1";

  const {
    step,
    loading,
    error,
    streak,
    cards,
    navigateCard,
    startSession,
    startSessionAndLoadQuestion,
    resumeSessionAndLoadQuestion,
    loadQuestion,
    refreshQuestion,
    submitAnswer,
    giveUp,
    reset,
  } = useSessionStore();

  const [finishOpen, setFinishOpen] = useState(false);
  const [answer, setAnswer] = useState<string>("");
  const [lastQuestionId, setLastQuestionId] = useState<string | null>(null);
  const [renderedQuestionId, setRenderedQuestionId] = useState<string | null>(null);
  // 判定闪光: 结果落地瞬间触发一次, 动画结束自毁
  const [flash, setFlash] = useState<{ id: string; correct: boolean } | null>(null);
  const startedRef = useRef(false);
  const [lastFlashedId, setLastFlashedId] = useState<string | null>(null);
  const swipeQuestionRef = useRef<string | null>(null);
  const swipeCardRef = useRef<QuestionSwipeHandle>(null);
  useEffect(() => {
    if (
      step.type === "answering" &&
      swipeQuestionRef.current &&
      step.question.question_id !== swipeQuestionRef.current
    ) {
      completeGuide("next");
      swipeQuestionRef.current = null;
    }
  }, [step]);

  // 答完最后一题后直接进入小结页(小结由后端在会话完成时自动生成)
  const goSummary = (sessionId: string, swiped = false) => {
    if (swiped) completeGuide("next");
    reset();
    navigate(`/learn/summary/${sessionId}`, { replace: true });
  };

  // 会话在服务端可续 (中断续答/继续清欠), 退出无损, 不做二次确认
  const exitSession = () => {
    reset();
    if ((window.history.state?.idx ?? 0) > 0) navigate(-1);
    else navigate("/", { replace: true });
  };

  useEffect(() => {
    if (step.type === "idle" && !startedRef.current) {
      if (sessionIdParam) {
        // 清欠会话等已存在会话入口(中断可续/继续清欠)
        startedRef.current = true;
        resumeSessionAndLoadQuestion(sessionIdParam);
      } else if (planId) {
        startedRef.current = true;
        if (autoStart) {
          startSessionAndLoadQuestion(planId);
        } else {
          startSession(planId);
        }
      }
    }
    return () => {
      reset();
      startedRef.current = false;
      // 退出会话停掉知识卡轮询 (byKp 缓存保留, 同 KP 重入省一次拉取)
      useKnowledgeCardStore.getState().resetTimers();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    planId,
    sessionIdParam,
    autoStart,
    startSession,
    startSessionAndLoadQuestion,
    resumeSessionAndLoadQuestion,
    reset,
  ]);

  // Reset answer state when question changes (event-driven, not effect-driven)
  const currentQuestionId =
    step.type === "answering" || step.type === "grading" || step.type === "result"
      ? step.question.question_id
      : null;
  if (currentQuestionId && currentQuestionId !== lastQuestionId) {
    setLastQuestionId(currentQuestionId);
    setAnswer("");
  }

  // Two frames ensure the delivered card has painted before another skip is accepted.
  useEffect(() => {
    if (!currentQuestionId) return;
    let second = 0;
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => setRenderedQuestionId(currentQuestionId));
    });
    return () => {
      cancelAnimationFrame(first);
      cancelAnimationFrame(second);
    };
  }, [currentQuestionId]);

  // --- 判定时刻: 全屏色 wash + 触觉 (第四幕的情绪顶点) ---
  const resultResponseId = step.type === "result" ? step.grading.response_id : null;

  // 闪光状态在渲染期派生 (配方同上文的 lastQuestionId): 新的 response_id
  // 到达即点燃, 动画结束由 onDone 熄灭
  if (
    resultResponseId &&
    resultResponseId !== lastFlashedId &&
    step.type === "result" &&
    !step.revisiting
  ) {
    setLastFlashedId(resultResponseId);
    setFlash({ id: resultResponseId, correct: step.grading.is_correct });
  }

  // 触觉是纯副作用, 走 effect; 每个 response_id 只触发一次
  useEffect(() => {
    if (!resultResponseId) return;
    const s = useSessionStore.getState().step;
    if (s.type !== "result" || s.grading.response_id !== resultResponseId || s.revisiting) return;
    if (s.grading.is_correct) {
      haptics.correct();
      if (useSessionStore.getState().streak === STREAK_MILESTONE) haptics.milestone();
    } else {
      haptics.wrong();
    }
  }, [resultResponseId]);

  // 只预取已有知识卡，生成与扣减由用户主动打开触发。
  useEffect(() => {
    const s = useSessionStore.getState().step;
    if (s.type === "answering" || s.type === "result") {
      void useKnowledgeCardStore.getState().prefetch(s.question.kp_id);
    }
  }, [currentQuestionId]);

  // --- Render based on state machine step ---

  if (step.type === "idle" && !planId && !sessionIdParam) {
    return (
      <div className="page learning-session">
        <div className="session-top-row">
          <SessionExitButton onClick={exitSession} />
        </div>
        <div className="session-loading">
          <p>未选择学习计划。</p>
          <button type="button" className="btn-primary" onClick={() => navigate("/")}>
            返回首页
          </button>
        </div>
      </div>
    );
  }

  if (step.type === "idle") {
    return (
      <div className="page learning-session">
        <div className="session-top-row">
          <SessionExitButton onClick={exitSession} />
        </div>
        {error && (
          <div className="error-banner" style={{ marginBottom: 16 }}>
            {error}
          </div>
        )}
        {loading ? (
          <PageLoading tall message="正在开始会话..." />
        ) : error ? (
          <div className="session-loading">
            <button type="button" className="btn-primary" onClick={() => navigate("/")}>
              返回首页
            </button>
          </div>
        ) : null}
      </div>
    );
  }

  if (step.type === "loading_question") {
    return (
      <QuestionLoading
        session={step.session}
        kpTitle={step.kpTitle}
        error={error}
        onExit={exitSession}
      />
    );
  }

  if (step.type === "overview") {
    const overview = step.session.overview;
    return (
      <div className="page learning-session">
        <div className="session-top-row">
          <SessionExitButton onClick={exitSession} />
        </div>
        {error && <div className="error-banner">{error}</div>}
        <SessionOverviewCard
          session={step.session}
          overview={overview || { new_count: 0, review_count: 0, estimated_minutes: 0 }}
          onStart={loadQuestion}
        />
      </div>
    );
  }

  if (step.type === "completed") {
    return (
      <div className="page learning-session">
        <SessionSummary
          summary={step.summary}
          onFinish={() => {
            reset();
            navigate("/");
          }}
        />
      </div>
    );
  }

  // step.type === "answering" | "grading" | "result"
  const q = step.question;
  const session = step.session;
  const isAnswering = step.type === "answering";
  const isGrading = step.type === "grading";
  const isResult = step.type === "result";

  const cardReady = renderedQuestionId === q.question_id;
  const isLastQuestion = session.status === "completed";
  const showSummaryNext = isResult && isLastQuestion && !step.revisiting;
  const unanswered = Array.from({ length: session.total_questions }, (_, i) => i).filter(
    (i) => !cards.some((card) => card.index === i && card.grading),
  );
  const finishSession = async () => {
    useSessionStore.setState({ loading: true, error: null });
    try {
      if (session.status !== "completed") await sessionApi.completeSession(session.id);
      goSummary(session.id);
    } catch (e) {
      useSessionStore.setState({ loading: false, error: String(e) });
    }
  };
  const navigateQuestion = async (direction: -1 | 1) => {
    if (!cardReady || loading || isGrading || finishOpen || (isAnswering && answer)) return;
    if (direction === 1 && showSummaryNext) {
      goSummary(session.id);
      return;
    }
    const index = q.question_index - 1 + direction;
    if (index >= session.total_questions) {
      if (unanswered.length) setFinishOpen(true);
      else goSummary(session.id);
      return;
    }
    swipeQuestionRef.current = q.question_id;
    await navigateCard(index);
  };
  const selectedAnswer = isResult ? (step.userAnswer ?? answer) : answer;
  const selectAnswer = (value: string) => {
    if (!isAnswering || loading || answer) return;
    haptics.light();
    setAnswer(value);
    const questionId = q.question_id;
    setTimeout(() => {
      const current = useSessionStore.getState().step;
      if (current.type === "answering" && current.question.question_id === questionId) {
        void submitAnswer(value).then(() => {
          if (useSessionStore.getState().step.type === "answering") setAnswer("");
        });
      }
    }, 300);
  };

  const progressCurrent = q.question_index;
  const progressTotal = q.total_questions;

  const renderCard = (index: number, active = false) => {
    if (!active && index === q.question_index && showSummaryNext)
      return <div className="question-card pager-placeholder">查看本轮小结</div>;
    const card = cards.find((c) => c.index === index);
    if (!card)
      return index >= session.total_questions ? (
        <div className="question-card pager-placeholder">
          {unanswered.length ? `还有 ${unanswered.length} 题未答` : "查看本轮小结"}
        </div>
      ) : (
        <QuestionSkeleton />
      );
    const grading = active ? (isResult ? step.grading : null) : card.grading;
    return (
      <SessionCard
        swipeRef={active ? swipeCardRef : undefined}
        question={active ? q : card.question}
        sessionId={session.id}
        userId={session.user_id}
        onSubmitStructured={(value) => void submitAnswer(value)}
        grading={grading}
        phase={
          active
            ? isGrading
              ? "grading"
              : isResult
                ? "result"
                : "answering"
            : grading
              ? "result"
              : "answering"
        }
        active={active}
        revisiting={!active || (isResult && !!step.revisiting)}
        loading={active && loading}
        selected={active ? selectedAnswer : (card.user_answer ?? "")}
        collapsed={card.collapsed ?? false}
        isLastQuestion={isLastQuestion}
        onSelect={selectAnswer}
        onRefresh={() => void refreshQuestion()}
        onGiveUp={() => void giveUp()}
        onToggleCollapsed={() =>
          useSessionStore.setState((state) => ({
            cards: state.cards.map((c) =>
              c.index === index ? { ...c, collapsed: !c.collapsed } : c,
            ),
          }))
        }
      />
    );
  };
  const cardKeyAt = (index: number) =>
    cards.find((card) => card.index === index)?.question.question_id ?? `placeholder-${index}`;

  return (
    <div data-guide-busy={isGrading || loading || !!error} className="page learning-session paging">
      <SessionTopBar
        current={progressCurrent}
        total={progressTotal}
        streak={streak}
        onExit={exitSession}
      />
      {error && <div className="error-banner">{error}</div>}
      <QuestionPager
        getSwipeHandler={(direction) => swipeCardRef.current?.getSwipeHandler(direction) ?? null}
        cardKey={q.question_id}
        previous={renderCard(q.question_index - 2)}
        previousKey={cardKeyAt(q.question_index - 2)}
        next={renderCard(q.question_index)}
        nextKey={showSummaryNext ? "session-summary" : cardKeyAt(q.question_index)}
        canPrevious={q.question_index > 1}
        canNext={true}
        disabled={!cardReady || loading || isGrading || finishOpen || (isAnswering && !!answer)}
        onNavigate={navigateQuestion}
      >
        {renderCard(q.question_index - 1, true)}
      </QuestionPager>
      <nav className="session-card-navigation" aria-label="题目导航">
        <button
          type="button"
          className="session-page-button"
          disabled={
            !cardReady || q.question_index <= 1 || loading || isGrading || (isAnswering && !!answer)
          }
          onClick={() => void navigateQuestion(-1)}
        >
          上一题
        </button>
        <span className="session-swipe-hint">内容由AI生成</span>
        <button
          type="button"
          data-guide="next"
          className="session-page-button"
          disabled={!cardReady || loading || isGrading || (isAnswering && !!answer)}
          onClick={() => void navigateQuestion(1)}
        >
          {showSummaryNext
            ? "查看小结"
            : q.question_index === session.total_questions
              ? "完成"
              : "下一题"}
        </button>
      </nav>
      <AlertDialog
        open={finishOpen}
        title={`还有 ${unanswered.length} 题未答`}
        description="未答题不计入正确率和掌握度评估，后续学习仍会安排。"
        confirmText="结束练习"
        cancelText="返回补答"
        variant="primary"
        pending={loading}
        onConfirm={() => void finishSession()}
        onCancel={() => {
          setFinishOpen(false);
          if (unanswered[0] !== undefined) void navigateCard(unanswered[0]);
        }}
      />
      {flash && (
        <VerdictFlash key={flash.id} correct={flash.correct} onDone={() => setFlash(null)} />
      )}
    </div>
  );
};

export default LearningSession;
