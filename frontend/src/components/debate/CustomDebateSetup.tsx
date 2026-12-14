import { useState } from "react";
import PressButton from "@/components/ui/PressButton";
import DebateTextarea from "./DebateTextarea";
import UIIcon from "@/components/ui/UIIcon";
import type { DebateSession } from "@/services/debate";

export default function CustomDebateSetup({
  session,
  pending,
  onConfirm,
}: {
  session: DebateSession;
  pending: boolean;
  onConfirm: (context: string, boundaries: string[]) => void;
}) {
  const [context, setContext] = useState(session.topic?.context ?? "");
  const [boundaries, setBoundaries] = useState(
    session.topic?.boundaries.length ? session.topic.boundaries : [""],
  );
  const valid = context.trim() && boundaries.length > 0 && boundaries.every((line) => line.trim());
  return (
    <form
      className="debate-custom-setup"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && !pending)
          onConfirm(
            context.trim(),
            boundaries.map((line) => line.trim()),
          );
      }}
    >
      <p className="debate-setup-goal">学习目标 · {session.goal_name}</p>
      <div className="debate-validation-badge">
        <UIIcon name="check" width="18" height="18" />
        <strong>可辩性校验通过</strong>
        <span>辩题已确认</span>
      </div>
      <section>
        <h2>辩题</h2>
        <p className="debate-confirmed-title">{session.custom_title}</p>
      </section>
      <label className="debate-setup-field">
        <span>本场场景</span>
        <DebateTextarea
          value={context}
          onChange={(event) => setContext(event.target.value)}
          maxLength={200}
          rows={2}
          disabled={pending}
        />
      </label>
      <section className="debate-boundaries">
        <h2>讨论边界</h2>
        {boundaries.map((line, index) => (
          <div className="debate-boundary-row" key={index}>
            <DebateTextarea
              aria-label={`讨论边界 ${index + 1}`}
              value={line}
              rows={1}
              ref={(node) => {
                if (node) {
                  node.style.height = "auto";
                  node.style.height = `${Math.max(44, node.scrollHeight + 2)}px`;
                }
              }}
              maxLength={160}
              disabled={pending}
              onChange={(event) =>
                setBoundaries((current) =>
                  current.map((item, i) => (i === index ? event.target.value : item)),
                )
              }
            />
            <PressButton
              className="ui-icon-button"
              aria-label={`移除边界 ${index + 1}`}
              disabled={pending || boundaries.length === 1}
              onClick={() => setBoundaries((current) => current.filter((_, i) => i !== index))}
            >
              −
            </PressButton>
          </div>
        ))}
        {boundaries.length < 5 && (
          <PressButton
            className="debate-add-boundary"
            disabled={pending}
            onClick={() => setBoundaries((current) => [...current, ""])}
          >
            ＋ 添加边界
          </PressButton>
        )}
      </section>
      <div className="debate-fixed-positions">
        <p>
          <strong>正方</strong>
          <span>{session.topic?.pro_position}</span>
        </p>
        <p>
          <strong>反方</strong>
          <span>{session.topic?.con_position}</span>
        </p>
      </div>
      <div className="debate-setup-actions">
        <PressButton type="submit" className="debate-primary" disabled={pending || !valid}>
          {pending ? "正在保存…" : "确认并选边"}
        </PressButton>
        <p className="debate-form-hint">完善场景与讨论边界后，即可选择立场</p>
      </div>
    </form>
  );
}
