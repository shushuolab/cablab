import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import { createDebate, type DebateSession, type DebateRoundCount } from "@/services/debate";
import DebateRounds from "./DebateRounds";
import { createUuid } from "@/utils/uuid";
import { AppError } from "@/services/api";
import { useToastStore } from "@/stores/toast";
import DebateTopicForm, { DebateModeSwitch, type TopicMode } from "./DebateTopicForm";

export default function CustomDebateRejected({ session }: { session: DebateSession }) {
  const navigate = useNavigate();
  const [title, setTitle] = useState(session.custom_title ?? "");
  const [pending, setPending] = useState(false);
  const [roundLimit, setRoundLimit] = useState<DebateRoundCount>(session.round_limit ?? 5);
  const [error, setError] = useState("");
  const request = useRef(createUuid());
  const busy = useRef(false);
  async function submit() {
    if (busy.current || !title.trim()) return;
    if (!session.outline_id) {
      navigate("/scenes/debate", { state: { mode: "custom", customTitle: title, roundLimit } });
      return;
    }
    busy.current = true;
    setPending(true);
    setError("");
    try {
      const result = await createDebate(
        session.outline_id,
        session.user_mascot,
        request.current,
        title.trim(),
        roundLimit,
      );
      navigate(`/scenes/debate/${result.id}`, { replace: true });
    } catch (err) {
      if (err instanceof AppError && err.status === 429) {
        useToastStore.getState().showToast(err.detail);
      } else setError(err instanceof Error ? err.message : "暂时未能完成，请重试");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const entry = (mode: TopicMode) =>
    navigate("/scenes/debate", {
      state: { mode, customTitle: title, outlineId: session.outline_id, roundLimit },
    });
  return (
    <div className="debate-custom-rejected">
      <DebateModeSwitch mode="custom" onChange={entry} disabled={pending} />
      <PressButton
        className="debate-goal-selector"
        onClick={() => entry("custom")}
        disabled={pending}
      >
        <UIIcon name="book" />
        <strong>学习目标</strong>
        <span>{session.goal_name}</span>
        <UIIcon name="next" width="16" height="16" />
      </PressButton>
      {error && (
        <p className="debate-error" role="alert">
          {error}
        </p>
      )}
      <DebateRounds
        value={roundLimit}
        disabled={pending}
        onChange={(value) => {
          setRoundLimit(value);
          request.current = createUuid();
        }}
      />
      <DebateTopicForm
        value={title}
        onChange={(value) => {
          setTitle(value);
          request.current = createUuid();
        }}
        onSubmit={() => void submit()}
        pending={pending}
        reason={session.topic?.reason}
        suggestion={session.topic?.suggested_title}
      />
    </div>
  );
}
