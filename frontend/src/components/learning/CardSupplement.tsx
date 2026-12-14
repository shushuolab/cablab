import { useId, useState } from "react";
import type { CardSection } from "@/types/knowledgeCard";
import MarkdownText from "@/components/MarkdownText";
import DiagramButton from "./DiagramButton";

export default function CardSupplement({ sections }: { sections: CardSection[] }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className="kc-supplement">
      <DiagramButton
        className="kc-supplement-head"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((value) => !value)}
      >
        <span>补充说明</span>
        <span className={`kd-chevron${open ? " is-open" : ""}`} aria-hidden="true" />
      </DiagramButton>
      <div id={id} hidden={!open}>
        {sections.map((section, index) => (
          <MarkdownText key={index} content={section.body_markdown} />
        ))}
      </div>
    </div>
  );
}
