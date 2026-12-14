import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import type { MaterialBlock } from "@/services/learningMaterials";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";

export default function MaterialIssues({
  blocks,
  initialIssues,
  expanded,
  onToggle,
  busy,
  onRead,
  onEdit,
  onAssist,
  onExclude,
}: {
  blocks: MaterialBlock[];
  initialIssues: MaterialBlock[];
  expanded: ReadonlySet<string>;
  onToggle: (id: string) => void;
  busy: boolean;
  onRead: (block: MaterialBlock) => void;
  onEdit: (block: MaterialBlock) => void;
  onAssist?: (block: MaterialBlock) => void;
  onExclude: (block: MaterialBlock) => void;
}) {
  const issues = blocks.filter((block) => block.status === "needs_input");
  const hasUsableContent = blocks.some((block) => block.status === "ready");
  const listed = [
    ...initialIssues,
    ...issues.filter((block) => !initialIssues.some((initial) => initial.id === block.id)),
  ];
  return (
    <>
      {listed.length > 0 && <AIGeneratedNotice />}
      {!issues.length && (
        <div className="mf-issues-complete">
          <UIIcon name="check" />
          <strong>{hasUsableContent ? "资料问题已处理" : "所有段落均未采用"}</strong>
          <p>
            {hasUsableContent
              ? "返回确认页，检查学习方案后继续。"
              : "请更新文件或停止使用这份资料，未采用的内容不会用于学习。"}
          </p>
        </div>
      )}
      <p className="mf-section-note">以下内容尚不能可靠用于学习，可修订或暂不采用。原文会保留。</p>
      {listed.map((original) => {
        const block = blocks.find((item) => item.id === original.id) ?? original;
        const resolved = block.status !== "needs_input";
        return (
          <section
            className={`mf-issue-card${resolved ? " mf-issue-card--resolved" : ""}`}
            key={block.id}
          >
            <div className="mf-issue-origin">
              {original.origin}
              <span>
                {resolved ? (block.status === "excluded" ? "已暂不采用" : "已修订") : "待处理"}
              </span>
            </div>
            <h3>{original.title || "资料段落"}</h3>
            <p
              className={
                expanded.has(block.id)
                  ? "mf-issue-description"
                  : "mf-issue-description mf-issue-description--collapsed"
              }
            >
              {original.issue}
            </p>
            <PressButton
              className="mf-header-action"
              aria-expanded={expanded.has(block.id)}
              onClick={() => onToggle(block.id)}
            >
              {expanded.has(block.id) ? "收起说明" : "展开说明"}
            </PressButton>
            <div className="mf-issue-actions">
              {onAssist && (
                <PressButton disabled={busy || resolved} onClick={() => onAssist(block)}>
                  请 AI 协助修订
                </PressButton>
              )}
              <PressButton disabled={busy || resolved} onClick={() => onEdit(block)}>
                手动修订
              </PressButton>
              <PressButton disabled={busy} onClick={() => onRead(block)}>
                查看上下文
              </PressButton>
              <PressButton disabled={busy || resolved} onClick={() => onExclude(block)}>
                暂不采用这段
              </PressButton>
            </div>
          </section>
        );
      })}
    </>
  );
}
