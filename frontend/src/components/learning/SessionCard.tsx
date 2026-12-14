import PressButton from "@/components/ui/PressButton";
import InteractiveAnswer from "./InteractiveAnswer";
import { interactiveTypes } from "@/utils/questionAnswers";
import { useEffect, useState } from "react";
import type { Ref } from "react";
import type { QuestionSwipeHandle } from "./QuestionPager";
import type { Question, QuestionAnswer } from "@/types/session";
import type { GradingResult as Grading } from "@/types/grading";
import SingleChoice from "./SingleChoice";
import TrueFalse from "./TrueFalse";
import GradingResult from "./GradingResult";
import QuestionFlipCard from "./QuestionFlipCard";
import QuestionMaterial from "./QuestionMaterial";

interface Props {
  question: Question;
  sessionId: string;
  userId: string;
  onSubmitStructured: (answer: QuestionAnswer) => void;
  grading: Grading | null;
  phase: "answering" | "grading" | "result";
  active: boolean;
  revisiting: boolean;
  loading: boolean;
  selected: QuestionAnswer | null;
  collapsed: boolean;
  isLastQuestion: boolean;
  onSelect: (answer: string) => void;
  onRefresh: () => void;
  onGiveUp: () => void;
  onToggleCollapsed: () => void;
  swipeRef?: Ref<QuestionSwipeHandle>;
}

/** The same keyed card remains mounted as it moves from a neighbor to the current page. */
export default function SessionCard({
  question: q,
  sessionId,
  userId,
  onSubmitStructured,
  grading,
  phase,
  active,
  revisiting,
  loading,
  selected,
  collapsed,
  isLastQuestion,
  onSelect,
  onRefresh,
  onGiveUp,
  onToggleCollapsed,
  swipeRef,
}: Props) {
  const content = q.content;
  const isAnswering = phase === "answering";
  const isGrading = phase === "grading";
  const isResult = phase === "result" && !!grading;
  const [wasResult, setWasResult] = useState(isResult);
  const [resultEntering, setResultEntering] = useState(isResult && active && !revisiting);
  if (wasResult !== isResult) {
    setWasResult(isResult);
    setResultEntering(isResult && active && !revisiting);
  }
  // Also settle when animationend is missed, or reduced motion disables the animation.
  useEffect(() => {
    if (!resultEntering) return;
    const timer = window.setTimeout(() => setResultEntering(false), 520);
    return () => window.clearTimeout(timer);
  }, [resultEntering]);
  const questionScroll = (
    <div className="question-scroll">
      <div
        className={`question-card${interactiveTypes.has(q.type) ? " has-interaction" : ""}`}
        key={q.question_id}
      >
        <div className="question-kp-tag">
          <svg
            className="kp-tag-icon"
            viewBox="0 0 24 24"
            width="12"
            height="12"
            fill="currentColor"
            aria-hidden="true"
          >
            <path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z" />
          </svg>
          <span className="kp-tag-text">{q.kp_title}</span>
        </div>
        {q.target_title && <div className="question-target">考点：{q.target_title}</div>}
        {isAnswering && (
          <PressButton
            type="button"
            className="btn-refresh-question"
            disabled={!active || loading || !!selected}
            onClick={() => onRefresh()}
            title="换一题"
            aria-label="换一题"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className={loading ? "refresh-spin" : ""}
            >
              <polyline points="23 4 23 10 17 10" />
              <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
            </svg>
          </PressButton>
        )}
        <QuestionMaterial key={q.question_id} content={content}>
          {interactiveTypes.has(q.type) ? (
            <InteractiveAnswer
              key={q.question_id}
              question={q}
              sessionId={sessionId}
              userId={userId}
              disabled={!active || !isAnswering || loading}
              onSubmit={onSubmitStructured}
              reveal={
                isResult
                  ? {
                      answer: selected,
                      standard: grading!.standard_answer,
                    }
                  : null
              }
            />
          ) : q.type === "true_false" ? (
            <TrueFalse
              selected={typeof selected === "string" ? selected : ""}
              onSelect={onSelect}
              disabled={!active || !isAnswering || loading || !!selected}
              pending={isGrading}
              reveal={
                isResult
                  ? {
                      selected: typeof selected === "string" ? selected || null : null,
                      standardAnswer: String(grading!.standard_answer).trim().toLowerCase(),
                      isCorrect: grading!.is_correct,
                    }
                  : null
              }
            />
          ) : (
            content.options && (
              <SingleChoice
                options={content.options}
                selected={typeof selected === "string" ? selected : ""}
                onSelect={onSelect}
                disabled={!active || !isAnswering || loading || !!selected}
                pending={isGrading}
                reveal={
                  isResult
                    ? {
                        selected: typeof selected === "string" ? selected || null : null,
                        standardAnswer: String(grading!.standard_answer).trim().toUpperCase(),
                        isCorrect: grading!.is_correct,
                      }
                    : null
                }
              />
            )
          )}
          {!isResult && (
            <div className="question-card-actions">
              <PressButton
                type="button"
                className="btn-give-up"
                disabled={!active || !isAnswering || loading || !!selected}
                onClick={onGiveUp}
              >
                不知道
              </PressButton>
            </div>
          )}
        </QuestionMaterial>
      </div>
    </div>
  );

  return (
    <div
      className={`session-card-pane${revisiting || !active ? " session-card-restored" : ""}`}
      data-question-id={q.question_id}
    >
      <QuestionFlipCard
        swipeRef={swipeRef}
        onQuestionSwipe={(direction) =>
          direction === 1 && isResult && !collapsed
            ? () => {
                setResultEntering(false);
                onToggleCollapsed();
              }
            : null
        }
        question={q}
        sessionId={sessionId}
        answered={isResult}
        active={active}
        delivered={active && !loading && isAnswering}
        locked={isGrading}
        disabled={!active || loading || (isAnswering && !!selected)}
        front={
          isResult ? (
            <div className={`session-result-body${resultEntering ? " result-entering" : ""}`}>
              <div className="question-area">{questionScroll}</div>
              <div
                className="result-sheet"
                onAnimationEnd={(event) => {
                  if (
                    event.target === event.currentTarget &&
                    event.animationName === "result-slide-up"
                  ) {
                    setResultEntering(false);
                  }
                }}
              >
                <GradingResult
                  key={grading.response_id}
                  preview={!active}
                  revisiting={revisiting}
                  question={q}
                  responseId={grading.response_id}
                  isCorrect={grading.is_correct}
                  grading={grading.ai_grading}
                  explanationStatus={grading.explanation_status}
                  standardAnswer={grading.standard_answer}
                  isBookmarked={grading.is_bookmarked}
                  isLastQuestion={isLastQuestion}
                  collapsed={!active || collapsed}
                  onToggleCollapsed={() => {
                    setResultEntering(false);
                    onToggleCollapsed();
                  }}
                />
              </div>
            </div>
          ) : (
            questionScroll
          )
        }
      />
    </div>
  );
}
