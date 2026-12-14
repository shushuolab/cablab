import { useLayoutEffect, useRef, useState } from "react";
import MarkdownText from "@/components/MarkdownText";
import AIGeneratedNotice from "@/components/common/AIGeneratedNotice";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import type {
  MaterialBlock,
  MaterialDetail,
  MaterialTurn,
  MaterialWorkspace,
} from "@/services/learningMaterials";
import { IconButton, Notice, SourceIcon, SourceTable, TextButton } from "./MaterialUi";

function columnName(index: number): string {
  let name = "";
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26))
    name = String.fromCharCode(65 + ((n - 1) % 26)) + name;
  return name;
}
export function TableEditor({
  block,
  onChange,
  disabled,
}: {
  block: MaterialBlock;
  onChange: (b: MaterialBlock) => void;
  disabled: boolean;
}) {
  const [cell, setCell] = useState<[number, number]>([0, 0]);
  const inputs = useRef(new Map<string, HTMLInputElement>());
  const rows = block.cells;
  const columns = Math.max(1, ...rows.map((row) => row.length));
  const [r, c] = cell;
  const update = (value: string) =>
    onChange({
      ...block,
      cells: rows.map((row, i) => (i === r ? row.map((v, j) => (j === c ? value : v)) : row)),
    });
  const activeValue = rows[r]?.[c] ?? "";
  const numeric = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(activeValue.trim());
  return (
    <div className="material-spreadsheet">
      <div className="material-formula-bar">
        <span>
          {columnName(c)}
          {r + 1}
        </span>
        <input
          aria-label="当前单元格内容"
          value={activeValue}
          maxLength={4000}
          disabled={disabled || !rows.length}
          onChange={(e) => update(e.target.value)}
          inputMode={numeric ? "decimal" : "text"}
        />
      </div>
      <div className="material-table-scroll material-edit-table-scroll" data-swipe-ignore>
        <table className="material-edit-table">
          <thead>
            <tr>
              <th aria-label="行号" />
              {Array.from({ length: columns }, (_, j) => (
                <th className={j === c ? "selected" : ""} key={j}>
                  {columnName(j)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i}>
                <th className={i === r ? "selected" : ""} scope="row">
                  {i + 1}
                </th>
                {row.map((value, j) => (
                  <td className={r === i && c === j ? "selected" : ""} key={j}>
                    <input
                      ref={(el) => {
                        const key = `${i}:${j}`;
                        if (el) inputs.current.set(key, el);
                        else inputs.current.delete(key);
                      }}
                      aria-label={`第 ${i + 1} 行第 ${j + 1} 列`}
                      value={value}
                      maxLength={4000}
                      disabled={disabled}
                      inputMode={
                        /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(value.trim()) ? "decimal" : "text"
                      }
                      onFocus={() => setCell([i, j])}
                      onKeyDown={(e) => {
                        const next =
                          e.key === "Enter"
                            ? [i + 1, j]
                            : e.key === "ArrowDown"
                              ? [i + 1, j]
                              : e.key === "ArrowUp"
                                ? [i - 1, j]
                                : null;
                        if (next && inputs.current.has(`${next[0]}:${next[1]}`)) {
                          e.preventDefault();
                          inputs.current.get(`${next[0]}:${next[1]}`)?.focus();
                        }
                      }}
                      onChange={(e) =>
                        onChange({
                          ...block,
                          cells: rows.map((line, ri) =>
                            ri === i ? line.map((v, ci) => (ci === j ? e.target.value : v)) : line,
                          ),
                        })
                      }
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="material-table-toolbar">
        <TextButton
          disabled={disabled || rows.length >= 200}
          onClick={() =>
            onChange({ ...block, cells: [...rows, Array.from({ length: columns }, () => "")] })
          }
        >
          <UIIcon name="plus" width="16" />
          新增行
        </TextButton>
        <TextButton
          disabled={disabled || columns >= 100}
          onClick={() => onChange({ ...block, cells: rows.map((row) => [...row, ""]) })}
        >
          <UIIcon name="plus" width="16" />
          新增列
        </TextButton>
        <IconButton
          icon="trash"
          label={`删除第 ${r + 1} 行`}
          disabled={disabled || !rows.length}
          onClick={() => {
            onChange({ ...block, cells: rows.filter((_, i) => i !== r) });
            setCell([Math.max(0, r - 1), c]);
          }}
        />
      </div>
      <p className="material-origin">{block.origin}</p>
      {Object.keys(block.formulas).length > 0 && (
        <Notice>表格含公式，修改后请核对计算结果。</Notice>
      )}
    </div>
  );
}
export function BlockEditor({
  detail,
  block,
  workspace,
  busy,
  onChange,
  onReset,
  onOriginal,
  onScope,
}: {
  detail: MaterialDetail;
  block: MaterialBlock;
  workspace: MaterialWorkspace;
  busy: boolean;
  onChange: (b: MaterialBlock) => void;
  onReset: () => void;
  onOriginal: () => void;
  onScope: () => void;
}) {
  const editor = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = editor.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.max(150, el.scrollHeight)}px`;
  }, [block.text, block.id]);
  return (
    <>
      <div className="material-editor-origin">
        <SourceIcon type={detail.file_type} />
        <span>
          {detail.title} · {block.origin}
        </span>
      </div>
      <label className="material-edit-label">
        标题
        <input
          className="material-title-editor"
          value={block.title}
          onChange={(e) => onChange({ ...block, title: e.target.value })}
          maxLength={240}
          disabled={busy}
        />
      </label>
      {block.kind === "table" ? (
        <TableEditor block={block} onChange={onChange} disabled={busy} />
      ) : (
        <label className="material-edit-label">
          正文
          <textarea
            ref={editor}
            className="material-editor"
            value={block.text}
            onChange={(e) => onChange({ ...block, text: e.target.value })}
            maxLength={40000}
            rows={4}
            disabled={busy}
          />
        </label>
      )}
      <p className="material-edit-status">用户修订 · 尚未正式生效</p>
      <div className="material-editor-tools">
        <TextButton onClick={onOriginal} disabled={busy}>
          <UIIcon name="file" width="17" />
          原文对照
        </TextButton>
        <TextButton onClick={onReset} disabled={busy}>
          <UIIcon name="swap" width="17" />
          撤销修改
        </TextButton>
      </div>
      {block.issue && (
        <Notice warning>
          <strong>待确认</strong>
          <p>{block.issue}</p>
          <TextButton
            disabled={busy}
            onClick={() => onChange({ ...block, status: "ready", issue: null })}
          >
            已核对，采用当前修订
          </TextButton>
        </Notice>
      )}
      <PressButton className="material-editor-binding" onClick={onScope} disabled={busy}>
        <strong>关联知识点</strong>
        <span>
          {block.kp_ids.length === 1
            ? (workspace.knowledge_points.find((p) => p.id === block.kp_ids[0])?.title ??
              "1 个知识点")
            : `${block.kp_ids.length} 个知识点`}
        </span>
        <UIIcon name="next" width="16" />
      </PressButton>
    </>
  );
}
function TextChange({ before, after }: { before: string; after: string }) {
  // Keep equations, code and Markdown readable; plain prose can use inline change marks.
  if (/[*_`$<>\\]|^#{1,6} |(?:^|\n)(?:- |\d+\. )|!\[|\]\(/.test(after))
    return <MarkdownText content={after} />;
  let prefix = 0;
  while (prefix < before.length && prefix < after.length && before[prefix] === after[prefix])
    prefix++;
  let suffix = 0;
  while (
    suffix < before.length - prefix &&
    suffix < after.length - prefix &&
    before[before.length - 1 - suffix] === after[after.length - 1 - suffix]
  )
    suffix++;
  return (
    <p className="material-diff-text">
      {after.slice(0, prefix)}
      <mark>{after.slice(prefix, suffix ? after.length - suffix : undefined)}</mark>
      {suffix ? after.slice(-suffix) : ""}
    </p>
  );
}
export function SuggestionView({
  suggestion,
  detail,
}: {
  suggestion: MaterialTurn;
  detail: MaterialDetail;
}) {
  const changes = (suggestion.blocks ?? []).filter(
    (b) => JSON.stringify(detail.blocks.find((old) => old.id === b.id)) !== JSON.stringify(b),
  );
  return (
    <div className="material-ai-suggestion">
      <AIGeneratedNotice />
      <div className="material-editor-origin">
        <SourceIcon type={detail.file_type} />
        <span>{detail.title}</span>
      </div>
      <div className="material-ai-response">
        <MarkdownText content={suggestion.response ?? "请检查修改建议后接受。"} />
      </div>
      {changes.map((block) => {
        const before = detail.blocks.find((b) => b.id === block.id);
        return (
          <section className="material-diff" key={block.id}>
            <h3>{block.title}</h3>
            <div className="material-diff-before">
              <h4>原内容</h4>
              {before ? (
                <>
                  <MarkdownText content={before.text} />
                  <SourceTable cells={before.cells} />
                </>
              ) : (
                <p>新增资料段落</p>
              )}
            </div>
            <div className="material-diff-after">
              <h4>建议修改</h4>
              {block.status === "excluded" ? (
                <p>暂不采用此段，原文保留。</p>
              ) : (
                <>
                  <TextChange before={before?.text ?? ""} after={block.text} />
                  <SourceTable cells={block.cells} />
                </>
              )}
              <p className="material-origin">{block.origin}</p>
            </div>
          </section>
        );
      })}
      <Notice>接受后更新草稿，原文仍可对照。</Notice>
    </div>
  );
}
export function ScopeView({
  workspace,
  block,
  ids,
  targets,
  busy,
  onIds,
  onTargets,
}: {
  workspace: MaterialWorkspace;
  block: MaterialBlock;
  ids: string[];
  targets: string[];
  busy: boolean;
  onIds: (ids: string[]) => void;
  onTargets: (targets: string[]) => void;
}) {
  const [expanded, setExpanded] = useState<string | null>(ids[0] ?? null);
  return (
    <>
      <div className="material-scope-intro">
        <p className="material-origin">{block.origin}</p>
        <h3>{block.title}</h3>
        <p className="material-muted">仅约束关联的知识点和考点</p>
      </div>
      <h3>关联知识点</h3>
      {workspace.knowledge_points.map((point) => (
        <section className="material-scope-group" key={point.id}>
          <div className="material-scope-parent">
            <PressButton
              className={`material-scope-check ${ids.includes(point.id) ? "selected" : ""}`}
              role="checkbox"
              aria-checked={ids.includes(point.id)}
              disabled={busy}
              onClick={() => {
                onIds(
                  ids.includes(point.id) ? ids.filter((id) => id !== point.id) : [...ids, point.id],
                );
                setExpanded(point.id);
              }}
            >
              <span className="material-checkbox">
                {ids.includes(point.id) && <UIIcon name="check" width="15" />}
              </span>
              <strong>{point.title}</strong>
            </PressButton>
            <PressButton
              className="material-scope-expand"
              aria-label={`${point.title}的考点`}
              aria-expanded={expanded === point.id}
              onClick={() => setExpanded((v) => (v === point.id ? null : point.id))}
            >
              <small>{point.targets.length} 个考点</small>
              <UIIcon name="next" width="16" className={expanded === point.id ? "expanded" : ""} />
            </PressButton>
          </div>
          {expanded === point.id && ids.includes(point.id) && (
            <div className="material-scope-targets">
              {point.targets.map((target) => (
                <PressButton
                  className="material-scope-row"
                  key={target}
                  role="checkbox"
                  aria-checked={targets.includes(target)}
                  disabled={busy}
                  onClick={() =>
                    onTargets(
                      targets.includes(target)
                        ? targets.filter((t) => t !== target)
                        : [...new Set([...targets, target])],
                    )
                  }
                >
                  <span
                    className={`material-checkbox ${targets.includes(target) ? "selected" : ""}`}
                  >
                    {targets.includes(target) && <UIIcon name="check" width="14" />}
                  </span>
                  <span>{target}</span>
                </PressButton>
              ))}
            </div>
          )}
        </section>
      ))}
      {!workspace.knowledge_points.length && (
        <p className="material-empty-text">
          请先在关联页采纳知识点建议，或回到目标对话生成知识点。
        </p>
      )}
      <Notice>未选择具体考点时，适用于所选知识点的全部考点。</Notice>
    </>
  );
}
