import { clearQuestionDraft } from "@/utils/questionAnswers";
import { create } from "zustand";
import type {
  Session,
  Question,
  SessionSummary,
  SessionCard,
  QuestionAnswer,
} from "@/types/session";
import type { GradingResult, Dispute } from "@/types/grading";
import * as sessionApi from "@/services/session";
import * as gradingApi from "@/services/grading";

// --- State machine types ---

type LearningStep =
  | { type: "idle" }
  | { type: "overview"; session: Session }
  | { type: "loading_question"; session: Session; kpTitle?: string | null }
  | { type: "answering"; session: Session; question: Question }
  | { type: "grading"; session: Session; question: Question }
  | {
      type: "result";
      session: Session;
      question: Question;
      grading: GradingResult;
      userAnswer?: QuestionAnswer | null;
      revisiting?: boolean;
    }
  | {
      type: "dispute";
      dispute: Dispute;
      grading: GradingResult;
      question: Question;
      session: Session;
    }
  | { type: "completed"; summary: SessionSummary };

interface SessionState {
  step: LearningStep;
  loading: boolean;
  error: string | null;
  /** 当前会话连续答对数 (答错/不知道归零; 会话开始或 reset 时清零) — 火苗展示与里程碑触觉用 */
  streak: number;
  cards: SessionCard[];
  syncCards: (sessionId: string) => Promise<void>;
  navigateCard: (index: number) => Promise<void>;

  // Actions
  startSession: (planId: string) => Promise<void>;
  startSessionAndLoadQuestion: (planId: string) => Promise<void>;
  resumeSessionAndLoadQuestion: (sessionId: string) => Promise<void>;
  loadQuestion: () => Promise<void>;
  _pollForQuestion: (session: Session, previous?: LearningStep) => Promise<void>;
  refreshQuestion: () => Promise<void>;
  submitAnswer: (answer: QuestionAnswer) => Promise<void>;
  giveUp: () => Promise<void>;
  startDispute: () => Promise<void>;
  sendDisputeMessage: (message: string) => Promise<void>;
  closeDispute: () => void;
  completeSession: () => Promise<void>;
  reset: () => void;
}

// Internal polling timer (not part of Zustand state)
let pollTimer: ReturnType<typeof setTimeout> | null = null;

// Track whether greeting generation is in progress (persists across panel close/reopen)
let greetingPending = false;

// Answer duration tracking: timestamp when question is displayed
let answerStartTime: number | null = null;
let activeQuestionId: string | null = null;
let requestEpoch = 0;

function clearPollTimer() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function questionFailure(
  error: unknown,
  session: Session,
): Pick<SessionState, "step" | "loading" | "error"> {
  return {
    step: { type: "overview", session },
    loading: false,
    error: error instanceof Error ? error.message : "操作未完成，请重试",
  };
}

export const useSessionStore = create<SessionState>((set, get) => ({
  step: { type: "idle" },
  loading: false,
  error: null,
  streak: 0,
  cards: [],

  syncCards: async (sessionId) => {
    const epoch = requestEpoch;
    const snapshot = await sessionApi.getSessionCards(sessionId);
    if (epoch !== requestEpoch) return;
    set({ cards: snapshot.cards });
  },

  navigateCard: async (index) => {
    const epoch = requestEpoch;
    const { step, cards, loading } = get();
    if (loading || (step.type !== "answering" && step.type !== "result")) return;
    if (index < 0 || index >= step.session.total_questions) return;
    clearPollTimer();
    const card = cards.find((c) => c.index === index);
    if (card?.grading) {
      // 回看先露出题目和作答, 需要时再展开解析。
      set({
        cards: cards.map((item) => (item.index === index ? { ...item, collapsed: true } : item)),
        step: {
          type: "result",
          session: step.session,
          question: card.question,
          grading: card.grading,
          userAnswer: card.user_answer ?? "",
          revisiting: true,
        },
        error: null,
        loading: false,
      });
      return;
    }
    if (step.session.status === "completed") return;
    // Existing cards paint immediately, while activation still gates all actions.
    const targetSession = { ...step.session, current_index: index };
    set({
      loading: true,
      error: null,
      step: card
        ? { type: "answering", session: targetSession, question: card.question }
        : { type: "loading_question", session: targetSession },
    });
    try {
      if (activeQuestionId) {
        await sessionApi.flushQuestionObservation(step.session.id, activeQuestionId);
        if (epoch !== requestEpoch) return;
      }
      const session = await sessionApi.navigateCard(step.session.id, index);
      if (epoch !== requestEpoch) return;
      await get()._pollForQuestion(session, step);
    } catch (e) {
      if (epoch !== requestEpoch) return;
      set(questionFailure(e, step.session));
    }
  },

  startSession: async (planId: string) => {
    const epoch = requestEpoch;
    set({ loading: true, error: null, streak: 0, cards: [] });
    try {
      const session = await sessionApi.createSession(planId);
      if (epoch !== requestEpoch) return;
      await get().syncCards(session.id);
      if (epoch !== requestEpoch) return;
      set({ step: { type: "overview", session }, loading: false });
    } catch (e) {
      if (epoch !== requestEpoch) return;
      set({ error: e instanceof Error ? e.message : "操作未完成，请重试", loading: false });
    }
  },

  startSessionAndLoadQuestion: async (planId: string) => {
    const epoch = requestEpoch;
    set({ loading: true, error: null, streak: 0, cards: [] });
    let session: Session | null = null;
    try {
      session = await sessionApi.createSession(planId);
      if (epoch !== requestEpoch) return;
      await get().syncCards(session.id);
      if (epoch !== requestEpoch) return;
      const cached = get().cards.find(
        (card) => card.index === session!.current_index && !card.grading,
      );
      set({
        step: cached
          ? { type: "answering", session, question: cached.question }
          : { type: "loading_question", session, kpTitle: null },
      });

      await get()._pollForQuestion(session);
    } catch (e) {
      if (epoch !== requestEpoch) return;
      set({ error: e instanceof Error ? e.message : "操作未完成，请重试", loading: false });
      if (session) {
        set({ step: { type: "overview", session } });
      }
    }
  },

  resumeSessionAndLoadQuestion: async (sessionId: string) => {
    const epoch = requestEpoch;
    // 清欠会话等"会话已存在"入口: 直接取会话并加载当前题(中断可续)
    // 连击从本次进入起算 (历史对错不在会话载荷里, 也不值得为此加接口)
    set({ loading: true, error: null, streak: 0, cards: [] });
    let session: Session | null = null;
    try {
      const snapshot = await sessionApi.getSessionCards(sessionId);
      if (epoch !== requestEpoch) return;
      session = snapshot.session;
      set({ cards: snapshot.cards });
      if (epoch !== requestEpoch) return;
      const cached = get().cards.find(
        (card) => card.index === session!.current_index && !card.grading,
      );
      set({
        step: cached
          ? { type: "answering", session, question: cached.question }
          : { type: "loading_question", session, kpTitle: null },
      });

      await get()._pollForQuestion(session);
    } catch (e) {
      if (epoch !== requestEpoch) return;
      set({ error: e instanceof Error ? e.message : "操作未完成，请重试", loading: false });
      if (session) {
        set({ step: { type: "overview", session } });
      }
    }
  },

  loadQuestion: async () => {
    const { step } = get();
    if (step.type !== "overview" && step.type !== "result") return;
    const session =
      step.type === "overview" ? step.session : step.type === "result" ? step.session : null;
    if (!session) return;

    if (step.type === "result") {
      await get().navigateCard(step.question.question_index);
      return;
    }
    clearPollTimer();
    set({ loading: true, error: null, step: { type: "loading_question", session, kpTitle: null } });
    await get()._pollForQuestion(session);
  },

  _pollForQuestion: async (session: Session, previous?: LearningStep) => {
    const epoch = requestEpoch;
    try {
      const result = await sessionApi.pollNextQuestion(session.id);
      if (epoch !== requestEpoch) return;
      if ("status" in result && result.status === "pending") {
        // 后端还在生成中，此时才切换到加载状态 (携带 KP 标题供骨架屏展示)
        set({
          step: { type: "loading_question", session, kpTitle: result.kp_title ?? null },
        });
        pollTimer = setTimeout(() => {
          get()._pollForQuestion(session, previous);
        }, 2000);
        return;
      }
      // Got question
      const question = result as Question;
      activeQuestionId = question.question_id;
      answerStartTime = Date.now();
      set({ step: { type: "answering", session, question }, loading: false });
    } catch (e) {
      if (epoch !== requestEpoch) return;
      // Navigation may already have changed the server target. Retry from that
      // session instead of letting the previous card submit to a stale target.
      set(questionFailure(e, session));
    }
  },

  refreshQuestion: async () => {
    const epoch = requestEpoch;
    const { step } = get();
    if (step.type !== "answering") return;
    const { session, question: oldQuestion } = step;

    if (get().loading) return;

    clearPollTimer();
    set({ loading: true, error: null });
    try {
      const question = await sessionApi.regenerateQuestion(session.id, oldQuestion.question_id);
      if (epoch !== requestEpoch) return;
      activeQuestionId = question.question_id;
      clearQuestionDraft(session.user_id, session.id, oldQuestion.question_id);
      answerStartTime = Date.now();
      set({ step: { type: "answering", session, question }, loading: false });
    } catch (e) {
      if (epoch !== requestEpoch) return;
      // Restore previous answering state on failure
      set({
        step: { type: "answering", session, question: oldQuestion },
        error: e instanceof Error ? e.message : "操作未完成，请重试",
        loading: false,
      });
    }
  },

  submitAnswer: async (answer: QuestionAnswer) => {
    const epoch = requestEpoch;
    const { step } = get();
    if (step.type !== "answering") return;
    // 换一题进行中禁止提交，避免答案提交到旧题目
    if (get().loading) return;

    const { session, question } = step;
    const durationSeconds = answerStartTime ? (Date.now() - answerStartTime) / 1000 : undefined;
    answerStartTime = null;
    set({
      loading: true,
      error: null,
      step: { type: "grading", session, question },
    });
    try {
      const grading = await gradingApi.submitAnswer(
        step.session.id,
        step.question.question_id,
        answer,
        false,
        durationSeconds,
      );
      if (epoch !== requestEpoch) return;
      clearQuestionDraft(session.user_id, session.id, question.question_id);
      activeQuestionId = null;
      const updatedSession = {
        ...step.session,
        current_index: grading.current_index,
        total_questions: grading.total_questions,
        completed_count: step.session.completed_count + 1,
        status: grading.session_completed ? ("completed" as const) : ("in_progress" as const),
      };
      set({
        step: {
          type: "result",
          session: updatedSession,
          question: step.question,
          grading,
          userAnswer: grading.user_answer,
        },
        loading: false,
        streak: grading.is_correct ? get().streak + 1 : 0,
      });
    } catch (e) {
      if (epoch !== requestEpoch) return;
      // Revert to answering state so user can retry on timeout/error
      set({
        error: e instanceof Error ? e.message : "操作未完成，请重试",
        loading: false,
        step: { type: "answering", session, question },
      });
    }
  },

  giveUp: async () => {
    const epoch = requestEpoch;
    const { step } = get();
    if (step.type !== "answering") return;
    // 换一题进行中禁止放弃，避免提交到旧题目
    if (get().loading) return;

    const { session, question } = step;
    const durationSeconds = answerStartTime ? (Date.now() - answerStartTime) / 1000 : undefined;
    answerStartTime = null;
    set({
      loading: true,
      error: null,
      step: { type: "grading", session, question },
    });
    try {
      const grading = await gradingApi.submitAnswer(
        step.session.id,
        step.question.question_id,
        null,
        true,
        durationSeconds,
      );
      if (epoch !== requestEpoch) return;
      clearQuestionDraft(session.user_id, session.id, question.question_id);
      activeQuestionId = null;
      const updatedSession = {
        ...step.session,
        current_index: grading.current_index,
        total_questions: grading.total_questions,
        completed_count: step.session.completed_count + 1,
        status: grading.session_completed ? ("completed" as const) : ("in_progress" as const),
      };
      set({
        step: {
          type: "result",
          session: updatedSession,
          question: step.question,
          grading,
          userAnswer: null,
        },
        loading: false,
        streak: 0,
      });
    } catch (e) {
      if (epoch !== requestEpoch) return;
      // Revert to answering state so user can retry on timeout/error
      set({
        error: e instanceof Error ? e.message : "操作未完成，请重试",
        loading: false,
        step: { type: "answering", session, question },
      });
    }
  },

  startDispute: async () => {
    const { step } = get();
    if (step.type !== "result") return;

    set({ loading: true, error: null });
    try {
      // Try to load existing dispute, or create a new one
      let dispute = await gradingApi.getDisputeByResponse(step.grading.response_id);
      if (!dispute) {
        dispute = await gradingApi.createDispute(step.grading.response_id);
      }
      set({
        step: {
          type: "dispute",
          dispute,
          grading: step.grading,
          question: step.question,
          session: step.session,
        },
        loading: false,
      });

      // If dispute has no dialogue and greeting is not already in progress, generate one
      if (dispute.dialogue.length === 0 && !greetingPending) {
        greetingPending = true;
        const disputeId = dispute.id;
        (async () => {
          set({ loading: true });
          try {
            const updatedDispute = await gradingApi.generateGreeting(disputeId);
            // Only update if still in dispute state for the same dispute
            const currentStep = get().step;
            if (currentStep.type === "dispute" && currentStep.dispute.id === disputeId) {
              set({
                step: { ...currentStep, dispute: updatedDispute },
                loading: false,
              });
            }
          } catch {
            // Ignore greeting generation failure
            set({ loading: false });
          } finally {
            greetingPending = false;
          }
        })();
      }
    } catch (e) {
      set({ error: e instanceof Error ? e.message : "操作未完成，请重试", loading: false });
    }
  },

  sendDisputeMessage: async (message: string) => {
    const { step } = get();
    if (step.type !== "dispute") return;

    // Optimistically append user message so it appears immediately
    const userMsg = {
      role: "user" as const,
      content: message,
      timestamp: new Date().toISOString(),
    };
    set({
      loading: true,
      error: null,
      step: {
        ...step,
        dispute: { ...step.dispute, dialogue: [...step.dispute.dialogue, userMsg] },
      },
    });

    try {
      const dispute = await gradingApi.chatDispute(step.dispute.id, message);
      set({
        step: {
          ...step,
          dispute,
        },
        loading: false,
      });
    } catch (e) {
      set({ error: e instanceof Error ? e.message : "操作未完成，请重试", loading: false });
    }
  },

  closeDispute: () => {
    const { step } = get();
    if (step.type !== "dispute") return;
    set({
      step: {
        type: "result",
        session: step.session,
        question: step.question,
        grading: step.grading,
      },
    });
  },

  completeSession: async () => {
    const { step } = get();
    const session =
      step.type === "result" ? step.session : step.type === "overview" ? step.session : null;
    if (!session) return;

    clearPollTimer();
    set({ loading: true, error: null });
    try {
      await sessionApi.completeSession(session.id);
      const summary = await sessionApi.getSessionSummary(session.id);
      set({ step: { type: "completed", summary }, loading: false });
    } catch (e) {
      set({ error: e instanceof Error ? e.message : "操作未完成，请重试", loading: false });
    }
  },

  reset: () => {
    requestEpoch += 1;
    clearPollTimer();
    greetingPending = false;
    answerStartTime = null;
    activeQuestionId = null;
    set({ step: { type: "idle" }, loading: false, error: null, streak: 0, cards: [] });
  },
}));

// Keep the durable card snapshot in step with refreshed questions and explanations.
useSessionStore.subscribe((state) => {
  const { step, cards } = state;
  if (step.type !== "answering" && step.type !== "result") return;
  const index = step.question.question_index - 1;
  const previous = cards.find((c) => c.index === index);
  const grading = step.type === "result" ? step.grading : null;
  if (previous?.question === step.question && previous?.grading === grading) return;
  const card: SessionCard = {
    ...(previous?.question.question_id === step.question.question_id ? previous : {}),
    index,
    question: step.question,
    grading,
    user_answer: step.type === "result" ? (step.userAnswer ?? previous?.user_answer ?? null) : null,
  };
  useSessionStore.setState({ cards: [...cards.filter((c) => c.index !== index), card] });
});
