import { useState } from "react";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import { useChatAttachments } from "@/components/common/chatAttachmentContext";
import type { GuidedDraft } from "@/types/guidedOutline";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";

/** Review optional additions before the chapter overview; materials stay in the confirmation page. */
export default function GoalPlanDetails({ draft, busy }: { draft: GuidedDraft; busy: boolean }) {
  const controller = useChatAttachments();
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());
  const [expandedProposals, setExpandedProposals] = useState<Set<string>>(() => new Set());
  const [handledProposals, setHandledProposals] = useState<Set<string>>(() => new Set());
  const proposals = (controller?.workspace?.materials ?? [])
    .filter((material) => material.selected)
    .flatMap((material) =>
      material.proposals
        .filter((proposal) => !proposal.accepted || handledProposals.has(proposal.id))
        .map((proposal) => ({ material, proposal })),
    );
  return (
    <>
      <AIGeneratedNotice />
      {proposals.length > 0 && (
        <section className="mf-group mf-plan-suggestions">
          <h3 className="mf-section-heading">
            <span>建议补充 · {proposals.filter(({ proposal }) => !proposal.accepted).length}</span>
            <small>可选</small>
          </h3>
          <p className="mf-section-note">根据资料发现的补充内容，可按需要加入。</p>
          {proposals.map(({ material, proposal }) => (
            <div
              className={`mf-proposal-row${proposal.accepted ? " mf-proposal-row--accepted" : ""}`}
              key={proposal.id}
            >
              <div>
                <PressButton
                  className="mf-proposal-detail"
                  aria-expanded={expandedProposals.has(proposal.id)}
                  onClick={() =>
                    setExpandedProposals((previous) => {
                      const next = new Set(previous);
                      if (next.has(proposal.id)) next.delete(proposal.id);
                      else next.add(proposal.id);
                      return next;
                    })
                  }
                >
                  <strong>{proposal.title}</strong>
                  <small>{expandedProposals.has(proposal.id) ? "收起说明" : "查看说明"}</small>
                </PressButton>
                {expandedProposals.has(proposal.id) && <p>{proposal.description}</p>}
              </div>
              <PressButton
                className="mf-proposal-accept"
                disabled={busy || controller?.busy || proposal.accepted}
                onClick={() => {
                  setHandledProposals((previous) => new Set(previous).add(proposal.id));
                  void controller?.acceptProposals(material.id, [proposal.id]);
                }}
              >
                {proposal.accepted ? "已加入" : "加入"}
              </PressButton>
            </div>
          ))}
        </section>
      )}
      <section className="mf-group mf-chapter-list">
        <h3>章节与知识点</h3>
        {(draft.chapters ?? []).map((chapter) => {
          const open = expanded.has(chapter.index);
          return (
            <div className="mf-plan-chapter" key={chapter.index}>
              <PressButton
                className="mf-chapter-toggle"
                aria-expanded={open}
                onClick={() =>
                  setExpanded((previous) => {
                    const next = new Set(previous);
                    if (next.has(chapter.index)) next.delete(chapter.index);
                    else next.add(chapter.index);
                    return next;
                  })
                }
              >
                <span className="mf-chapter-number">{chapter.index + 1}</span>
                <span>
                  <strong>{chapter.title}</strong>
                  <small>{chapter.knowledge_points.length} 个知识点</small>
                </span>
                <UIIcon name="next" width="16" className={open ? "mf-chevron-open" : undefined} />
              </PressButton>
              {open && (
                <div className="mf-chapter-points">
                  {chapter.knowledge_points.map((point, index) => (
                    <div className="mf-plan-point" key={point.id}>
                      <span className="mf-point-number">{index + 1}</span>
                      <div>
                        <strong>{point.title}</strong>
                        {point.description && <p>{point.description}</p>}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </section>
    </>
  );
}
