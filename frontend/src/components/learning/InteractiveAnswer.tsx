import { useState } from "react";
import type { Question, QuestionAnswer } from "@/types/session";
import PressButton from "@/components/ui/PressButton";
import { answerComplete, readQuestionDraft, saveQuestionDraft } from "@/utils/questionAnswers";
import StructuredAnswerReview from "./StructuredAnswerReview";
import "@/styles/question-interactions.css";

interface Props {
  question: Question;
  sessionId: string;
  userId: string;
  disabled: boolean;
  onSubmit?: (answer: QuestionAnswer) => void;
  reveal?: { answer: QuestionAnswer | null; standard: QuestionAnswer } | null;
}

export default function InteractiveAnswer({
  question,
  sessionId,
  userId,
  disabled,
  onSubmit,
  reveal,
}: Props) {
  const { type, content, question_id: id } = question;
  const [draft, setDraft] = useState<QuestionAnswer>(() =>
    readQuestionDraft(userId, sessionId, id, type, content),
  );
  const [selectedItem, setSelectedItem] = useState<string | null>(null);
  if (reveal) return <StructuredAnswerReview question={question} {...reveal} />;

  const ordered = Array.isArray(draft) ? draft : [];
  const mapping = typeof draft === "object" && !Array.isArray(draft) ? draft : {};
  const update = (value: QuestionAnswer) => {
    if (disabled) return;
    setDraft(value);
    saveQuestionDraft(userId, sessionId, id, value);
  };
  const remaining =
    (content.items?.length ?? 0) -
    (type === "sequence" ? ordered.length : Object.keys(mapping).length);
  return (
    <section
      className={`question-interaction qi-${type}`}
      data-swipe-ignore="true"
      aria-label={
        type === "sequence" ? "顺序重建" : type === "locate_correct" ? "定位纠错" : "归类整理"
      }
    >
      <p className="qi-instruction">
        {type === "sequence"
          ? "按顺序点选，点已排步骤可撤回"
          : type === "locate_correct"
            ? "点选有问题的句子，再选择修正方式"
            : "先点条目，再点类别放入"}
      </p>
      {type === "sequence" && (
        <>
          <div className="qi-heading">
            <h3>你的顺序</h3>
            <PressButton
              className="qi-reset"
              disabled={disabled || !ordered.length}
              onClick={() => update([])}
            >
              重排
            </PressButton>
          </div>
          <ol className="qi-sequence-list">
            {content.items?.map((_, index) => {
              const item = content.items?.find((i) => i.id === ordered[index]);
              return (
                <li key={index} className={`qi-step${item ? " filled" : ""}`}>
                  <span className="qi-number">{index + 1}</span>
                  {item ? (
                    <PressButton
                      className="qi-slot"
                      aria-label={`移除${item.text}`}
                      disabled={disabled}
                      onClick={() => update(ordered.filter((entry) => entry !== item.id))}
                    >
                      <span>{item.text}</span>
                      <span className="qi-remove" aria-hidden="true">
                        ×
                      </span>
                    </PressButton>
                  ) : (
                    <div className={`qi-slot${index === ordered.length ? " next" : ""}`}>
                      <span>{index === ordered.length ? "点选下方步骤" : "待排列"}</span>
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          {remaining > 0 && (
            <>
              <h3>待排列</h3>
              <div className="qi-pending">
                {content.items
                  ?.filter((item) => !ordered.includes(item.id))
                  .map((item) => (
                    <PressButton
                      className="qi-tile"
                      key={item.id}
                      disabled={disabled}
                      onClick={() => update([...ordered, item.id])}
                    >
                      {item.text}
                    </PressButton>
                  ))}
              </div>
            </>
          )}
        </>
      )}
      {type === "locate_correct" && (
        <>
          <div className="qi-passage" role="group" aria-label="选择有问题的句子">
            {content.segments?.map((item) => (
              <PressButton
                key={item.id}
                disabled={disabled}
                aria-pressed={mapping.segment_id === item.id}
                className={`qi-sentence${mapping.segment_id === item.id ? " selected" : ""}`}
                onClick={() => {
                  if (mapping.segment_id !== item.id) update({ segment_id: item.id });
                }}
              >
                {item.text}
              </PressButton>
            ))}
          </div>
          {mapping.segment_id && (
            <>
              <h3>如何修正这句话？</h3>
              <div className="qi-pending" role="group" aria-label="选择修正方式">
                {content.corrections?.map((item) => (
                  <PressButton
                    key={item.id}
                    disabled={disabled}
                    aria-pressed={mapping.option_id === item.id}
                    className={`qi-tile${mapping.option_id === item.id ? " selected" : ""}`}
                    onClick={() => update({ ...mapping, option_id: item.id })}
                  >
                    <span>{item.text}</span>
                    {mapping.option_id === item.id && <span aria-hidden="true">✓</span>}
                  </PressButton>
                ))}
              </div>
            </>
          )}
        </>
      )}
      {type === "classification" && (
        <>
          <h3>待归类</h3>
          <div className="qi-unassigned">
            {content.items
              ?.filter((item) => !mapping[item.id])
              .map((item) => (
                <PressButton
                  key={item.id}
                  className={`qi-tile${selectedItem === item.id ? " selected" : ""}`}
                  disabled={disabled}
                  aria-pressed={selectedItem === item.id}
                  onClick={() => setSelectedItem(item.id)}
                >
                  {item.text}
                </PressButton>
              ))}
          </div>
          <p className="qi-selection" aria-live="polite">
            {selectedItem
              ? `已选「${content.items?.find((item) => item.id === selectedItem)?.text}」，点下方类别放入`
              : remaining
                ? "选择一个条目"
                : "全部归类完成，可继续调整"}
          </p>
          <div className="qi-categories">
            {content.categories?.map((category) => (
              <div className={`qi-category${selectedItem ? " accepting" : ""}`} key={category.id}>
                <PressButton
                  className="qi-category-target"
                  disabled={disabled || !selectedItem}
                  aria-label={`放入${category.text}`}
                  onClick={() => {
                    if (selectedItem) {
                      update({ ...mapping, [selectedItem]: category.id });
                      setSelectedItem(null);
                    }
                  }}
                >
                  <strong>{category.text}</strong>
                  {!content.items?.some((item) => mapping[item.id] === category.id) && (
                    <span className="qi-empty">点这里放入</span>
                  )}
                </PressButton>
                <div className="qi-assigned">
                  {content.items
                    ?.filter((item) => mapping[item.id] === category.id)
                    .map((item) => (
                      <div
                        key={item.id}
                        className={`qi-chip${selectedItem === item.id ? " selected" : ""}`}
                      >
                        <PressButton
                          disabled={disabled}
                          aria-label={`重新归类${item.text}`}
                          onClick={() => setSelectedItem(item.id)}
                        >
                          {item.text}
                        </PressButton>
                        <PressButton
                          className="qi-remove"
                          disabled={disabled}
                          aria-label={`移除${item.text}`}
                          onClick={() => {
                            const next = { ...mapping };
                            delete next[item.id];
                            update(next);
                            setSelectedItem(null);
                          }}
                        >
                          ×
                        </PressButton>
                      </div>
                    ))}
                </div>
              </div>
            ))}
          </div>
        </>
      )}
      <div className="qi-submit-area">
        <p className="qi-remaining" aria-live="polite">
          {type === "locate_correct"
            ? !mapping.segment_id
              ? "请选择有问题的句子"
              : !mapping.option_id
                ? "请选择修正方式"
                : ""
            : remaining > 0
              ? `还差 ${remaining} 个${type === "sequence" ? "步骤" : "条目"}`
              : ""}
        </p>
        <PressButton
          className="btn-primary qi-submit"
          disabled={disabled || !answerComplete(type, content, draft)}
          onClick={() => onSubmit?.(draft)}
        >
          提交答案
        </PressButton>
      </div>
    </section>
  );
}
