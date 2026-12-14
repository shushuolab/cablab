import { useState } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import MarkdownText from "@/components/MarkdownText";
import { MaterialButton, SourceIcon, SourceTable } from "./MaterialUi";
import { useChatAttachments } from "@/components/common/chatAttachmentContext";
import type { LearningSource } from "@/types/knowledgeCard";
import "@/styles/material-flow.css";

/** Quotes are frozen generation receipts, never inferred from today's document. */
export default function LearningSources({ sources }: { sources: LearningSource[] }) {
  const [selected, setSelected] = useState<LearningSource | null>(null);
  const controller = useChatAttachments();
  if (!sources.length) return null;
  const first = sources[0]!;
  return (
    <>
      <PressButton className="mf-source-link" onClick={() => setSelected(first)}>
        <UIIcon name="book" width="18" />
        <span>
          {first.title.replace(/\.(pdf|docx|xlsx|txt)$/i, "")} · {first.origin}
          {sources.length > 1 ? ` 等 ${sources.length} 处` : ""}
        </span>
        <UIIcon name="next" width="16" />
      </PressButton>
      {selected && (
        <BottomSheet title="资料来源" onClose={() => setSelected(null)} className="mf-source-sheet">
          <div className="mf-document-head">
            <SourceIcon type="pdf" />
            <div>
              <h3>{selected.title}</h3>
              <p>{selected.origin}</p>
            </div>
          </div>
          <blockquote>
            <MarkdownText content={selected.text} />
            <SourceTable cells={selected.cells} />
          </blockquote>
          <p className="mf-caption">本次讲解参考了这段内容</p>
          {sources.length > 1 && (
            <div className="mf-source-options">
              {sources.map((source) => (
                <PressButton
                  className="mf-setting-row"
                  aria-pressed={selected.reference === source.reference}
                  key={source.reference}
                  onClick={() => setSelected(source)}
                >
                  <span>
                    {source.title} · {source.origin}
                  </span>
                </PressButton>
              ))}
            </div>
          )}
          {controller?.workspace?.materials.some((m) => m.id === selected.material_id) && (
            <MaterialButton
              secondary
              onClick={() => {
                controller.openMaterials("reader", selected.material_id);
                setSelected(null);
              }}
            >
              查看当前资料
            </MaterialButton>
          )}
        </BottomSheet>
      )}
    </>
  );
}
