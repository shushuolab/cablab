import type { FC, ReactNode } from "react";
import type { QuestionContent } from "@/types/session";
import MascotArt from "@/components/home/MascotArt";
import MarkdownText from "@/components/MarkdownText";

interface Props {
  content: QuestionContent;
  children?: ReactNode;
}

/** Render dialogue and its question immediately, in sessions and history alike. */
const QuestionMaterial: FC<Props> = ({ content, children }) => {
  const dialogue = content.dialogue;

  if (!dialogue) {
    return (
      <>
        <div className="question-stem">
          <MarkdownText content={content.stem} />
        </div>
        {children}
      </>
    );
  }

  return (
    <>
      <section className="question-dialogue" aria-label="题目对话">
        <ol className="question-dialogue-messages">
          {dialogue.messages.map((message, index) => {
            const participant = dialogue.participants.find((p) => p.id === message.speaker)!;
            return (
              <li
                className={`question-dialogue-message question-dialogue-message--${participant.id}`}
                key={index}
              >
                <span className="question-dialogue-avatar" aria-hidden="true">
                  <MascotArt variant={participant.id} />
                </span>
                <div className="question-dialogue-body">
                  <span className="question-dialogue-name">{participant.name}</span>
                  <div className="question-dialogue-bubble">{message.text}</div>
                </div>
              </li>
            );
          })}
        </ol>
      </section>
      <div className="question-dialogue-answer">
        <div className="question-stem">
          <MarkdownText content={content.stem} />
        </div>
        {children}
      </div>
    </>
  );
};

export default QuestionMaterial;
