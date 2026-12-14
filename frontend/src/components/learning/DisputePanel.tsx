import AskGuide from "@/components/onboarding/AskGuide";
import { useAskGuide, ASK_PROMPTS } from "@/hooks/useAskGuide";
import { useEffect, useRef, useState } from "react";
import type { FC } from "react";
import type { Dispute as DisputeType, DialogueMessage } from "@/types/grading";
import MarkdownText from "@/components/MarkdownText";
import AIChatAvatar from "@/components/common/AIChatAvatar";
import ChatInput from "@/components/common/ChatInput";
import { ChatMaterialsButton } from "@/components/common/ChatAttachments";
import { AttachmentBatch, PendingAttachmentMessage } from "@/components/common/ChatAttachments";
import { useAgentActivityText } from "@/hooks/useAgentActivity";
import * as gradingApi from "@/services/grading";

interface Props {
  dispute: DisputeType;
  loading: boolean;
  onSend: (message: string) => void | Promise<void>;
}

const DisputePanel: FC<Props> = ({ dispute, loading, onSend }) => {
  const [input, setInput] = useState("");
  const { entered, onEnter } = useAskGuide();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const dialogueRef = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  useEffect(() => {
    if (nearBottom.current && dialogueRef.current)
      dialogueRef.current.scrollTop = dialogueRef.current.scrollHeight;
  }, [dispute.dialogue.length, loading]);

  // 回合进行中轮询 web 工具活动 → 三点气泡旁文案("正在查资料"等)
  const activityText = useAgentActivityText(
    loading ? () => gradingApi.getDisputeAgentActivity(dispute.id) : null,
    loading,
  );

  const hasOffTopic = (dispute.dialogue || []).some(
    (msg: DialogueMessage) => msg.role === "ai" && msg.off_topic === true,
  );
  const inputLocked = hasOffTopic;

  return (
    <div className="dispute-panel" data-guide-busy={loading}>
      <div className="mf-local-chat-heading">
        <span>题目答疑</span>
        <ChatMaterialsButton />
      </div>
      <div
        className="dispute-dialogue"
        ref={dialogueRef}
        onScroll={(event) => {
          const el = event.currentTarget;
          nearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100;
        }}
      >
        {(dispute.dialogue || []).map((msg: DialogueMessage, idx: number) => (
          <div
            key={idx}
            className={`dispute-msg ${msg.role}${msg.role === "ai" ? " ai-chat-row" : ""}`}
          >
            {msg.role === "ai" && <AIChatAvatar />}
            <div className="dispute-bubble">
              <MarkdownText content={msg.content} plainText={msg.role === "user"} />
            </div>
            <AttachmentBatch ids={msg.attachment_ids} />
          </div>
        ))}
        <PendingAttachmentMessage
          sentIds={dispute.dialogue.flatMap((message) => message.attachment_ids ?? [])}
        />
        {loading && (
          <div className="dispute-msg ai ai-chat-row">
            <AIChatAvatar />
            <div className="dispute-bubble thinking" aria-label="思考中">
              <span />
              <span />
              <span />
              {activityText && <em className="thinking-text">{activityText}</em>}
            </div>
          </div>
        )}
      </div>

      <AskGuide ready={!loading && !inputLocked} entered={entered} />
      {!loading && !inputLocked && (
        <div className="guide-prompts">
          {ASK_PROMPTS.map((prompt) => (
            <button
              type="button"
              key={prompt}
              onClick={() => {
                setInput(prompt);
                onEnter();
                textareaRef.current?.focus();
              }}
            >
              {prompt}
            </button>
          ))}
        </div>
      )}
      <ChatInput
        value={input}
        onValueChange={setInput}
        inputRef={textareaRef}
        dataGuide="ask"
        onFocus={onEnter}
        onSend={(message) => {
          nearBottom.current = true;
          return onSend(message);
        }}
        disabled={loading || inputLocked}
        placeholder={hasOffTopic ? "对话已结束" : "输入内容…"}
      />
    </div>
  );
};

export default DisputePanel;
