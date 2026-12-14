import type { Question, QuestionAnswer, QuestionItem } from "@/types/session";

type Mark = "correct" | "wrong" | "neutral";

function ReviewLine({ mark, text }: { mark: Mark; text: string }) {
  return (
    <div className={`qi-review-line ${mark}`}>
      {mark !== "neutral" && (
        <span
          className="qi-review-mark"
          role="img"
          aria-label={mark === "correct" ? "正确答案" : "你的错选"}
        >
          {mark === "correct" ? "✓" : "×"}
        </span>
      )}
      <span>{text}</span>
    </div>
  );
}

function ComparedItem({
  text,
  mistake,
  missing,
}: {
  text: string;
  mistake?: string;
  missing?: string;
}) {
  return (
    <li className="qi-review-item">
      <ReviewLine mark="correct" text={text} />
      {mistake && <ReviewLine mark="wrong" text={mistake} />}
      {missing && <p className="qi-review-missing">{missing}</p>}
    </li>
  );
}

function CorrectionChoices({
  title,
  items,
  standard,
  picked,
  solutionOnly,
}: {
  title: string;
  items: QuestionItem[];
  standard?: string;
  picked?: string;
  solutionOnly: boolean;
}) {
  const choices = solutionOnly ? items.filter((item) => item.id === standard) : items;
  return (
    <section aria-label={title}>
      <h3>{title}</h3>
      <ul className="qi-review-items">
        {choices.map((item) => (
          <li key={item.id}>
            <ReviewLine
              mark={item.id === standard ? "correct" : item.id === picked ? "wrong" : "neutral"}
              text={item.text}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function StructuredAnswerReview({
  question: { type, content },
  answer,
  standard,
  solutionOnly = false,
}: {
  question: Question;
  answer: QuestionAnswer | null;
  standard: QuestionAnswer;
  solutionOnly?: boolean;
}) {
  const { items = [], categories = [] } = content;
  if (type === "sequence") {
    const order = Array.isArray(standard) ? standard : [];
    const picked = Array.isArray(answer) ? answer : [];
    const textById = new Map(items.map((item) => [item.id, item.text]));
    return (
      <section className="question-interaction qi-review" aria-label="顺序重建">
        {!solutionOnly && <h3>正确顺序</h3>}
        <ol className="qi-review-order">
          {order.map((id, index) => {
            const pickedId = picked[index];
            const previous = pickedId === undefined ? undefined : textById.get(pickedId);
            return (
              <ComparedItem
                key={id}
                text={textById.get(id) ?? "未知条目"}
                mistake={previous && pickedId !== id ? `你选了：${previous}` : undefined}
                missing={picked.length > 0 && !previous ? "未排列" : undefined}
              />
            );
          })}
        </ol>
      </section>
    );
  }

  const solution =
    standard && typeof standard === "object" && !Array.isArray(standard) ? standard : {};
  const picked = answer && typeof answer === "object" && !Array.isArray(answer) ? answer : {};
  if (type === "locate_correct") {
    return (
      <section className="question-interaction qi-review" aria-label="定位纠错">
        <CorrectionChoices
          title="问题原句"
          items={content.segments ?? []}
          standard={solution.segment_id}
          solutionOnly={solutionOnly}
          picked={picked.segment_id}
        />
        <CorrectionChoices
          title="修正方式"
          items={content.corrections ?? []}
          standard={solution.option_id}
          solutionOnly={solutionOnly}
          picked={picked.option_id}
        />
      </section>
    );
  }

  const hasAnswer = Object.keys(picked).length > 0;
  return (
    <section className="question-interaction qi-review" aria-label="归类整理">
      {!solutionOnly && <h3>正确归类</h3>}
      {categories.map((category) => {
        const grouped = items.filter((item) => solution[item.id] === category.id);
        return (
          <section className="qi-review-group" key={category.id} aria-label={category.text}>
            <h4>{category.text}</h4>
            {grouped.length ? (
              <ul className="qi-review-items">
                {grouped.map((item) => {
                  const previous = categories.find((c) => c.id === picked[item.id]);
                  return (
                    <ComparedItem
                      key={item.id}
                      text={item.text}
                      mistake={
                        previous && previous.id !== category.id
                          ? `你的归类：${previous.text}`
                          : undefined
                      }
                      missing={hasAnswer && !previous ? "未归类" : undefined}
                    />
                  );
                })}
              </ul>
            ) : (
              <span className="qi-empty">无对应条目</span>
            )}
          </section>
        );
      })}
    </section>
  );
}
