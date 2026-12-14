import { useId, useState } from "react";
import type { CardDiagram, DiagramItem } from "@/types/knowledgeCard";
import DiagramButton from "./DiagramButton";
function Item({
  item,
  index,
  numbered = false,
}: {
  item: DiagramItem;
  index: number;
  numbered?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className={`kd-item${open ? " is-open" : ""}`}>
      <DiagramButton
        type="button"
        className="kd-item-head"
        aria-expanded={item.detail ? open : undefined}
        aria-controls={item.detail ? id : undefined}
        disabled={!item.detail}
        onClick={() => setOpen((value) => !value)}
      >
        {numbered && <span className="kd-number">{index + 1}</span>}
        <span className="kd-item-copy">
          <span className="kd-label">
            <span className="kd-label-text">{item.label}</span>
          </span>
          <span className="kd-summary">{item.summary}</span>
        </span>
        {item.detail && (
          <span className="kd-toggle" aria-hidden="true">
            {open ? "−" : "+"}
          </span>
        )}
      </DiagramButton>
      {item.detail && (
        <div id={id} className="kd-detail" hidden={!open}>
          {item.detail}
        </div>
      )}
    </div>
  );
}

function Group({
  group,
  open,
  onToggle,
}: {
  group: Extract<CardDiagram, { kind: "groups" }>["groups"][number];
  open: boolean;
  onToggle: () => void;
}) {
  const id = useId();
  return (
    <div className={`kd-group${open ? " is-open" : ""}`}>
      <DiagramButton
        type="button"
        className="kd-group-head"
        aria-expanded={open}
        aria-controls={id}
        onClick={onToggle}
      >
        <span className="kd-label">{group.label}</span>
        <span className="kd-count">{group.items.length} 项</span>
        <span className={`kd-chevron${open ? " is-open" : ""}`} aria-hidden="true" />
      </DiagramButton>
      <div id={id} className="kd-group-items" hidden={!open}>
        {group.items.map((item, i) => (
          <Item key={i} item={item} index={i} />
        ))}
      </div>
    </div>
  );
}

function Groups({ diagram }: { diagram: Extract<CardDiagram, { kind: "groups" }> }) {
  const [active, setActive] = useState<number | null>(null);
  return (
    <div className="kd-groups">
      {diagram.groups.map((group, index) => (
        <Group
          key={index}
          group={group}
          open={active === index}
          onToggle={() => setActive((value) => (value === index ? null : index))}
        />
      ))}
    </div>
  );
}

function Comparison({ diagram }: { diagram: Extract<CardDiagram, { kind: "comparison" }> }) {
  const [dimension, setDimension] = useState(0);
  const id = useId();
  return (
    <>
      <div className="kd-dimensions" role="group" aria-label="对比维度">
        {diagram.dimensions.map((label, index) => (
          <DiagramButton
            key={index}
            type="button"
            aria-pressed={dimension === index}
            aria-controls={id}
            onClick={() => setDimension(index)}
          >
            {label}
          </DiagramButton>
        ))}
      </div>
      <div id={id} className="kd-comparison" aria-live="polite">
        {diagram.objects.map((object, i) => {
          const value = object.values[dimension];
          if (!value) return null;
          return (
            <Item key={`${dimension}-${i}`} index={i} item={{ label: object.label, ...value }} />
          );
        })}
      </div>
    </>
  );
}

export default function KnowledgeDiagram({ diagram }: { diagram: CardDiagram }) {
  const id = useId();
  return (
    <section className={`kd-diagram kd-kind-${diagram.kind}`} aria-labelledby={id}>
      <div className="kc-section-heading" id={id}>
        {diagram.title}
      </div>
      <p className="kd-hint">
        {diagram.kind === "steps"
          ? "按顺序理解，点开查看细节"
          : diagram.kind === "groups"
            ? "展开分组，查看组成与要点"
            : "切换维度，对照理解差异"}
      </p>
      {diagram.kind === "steps" && (
        <ol className="kd-steps">
          {diagram.steps.map((item, index) => (
            <li key={index}>
              <Item item={item} index={index} numbered />
              {index < diagram.steps.length - 1 && (
                <span className="kd-arrow" aria-hidden="true">
                  ↓
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
      {diagram.kind === "groups" && <Groups diagram={diagram} />}
      {diagram.kind === "comparison" && <Comparison diagram={diagram} />}
    </section>
  );
}
