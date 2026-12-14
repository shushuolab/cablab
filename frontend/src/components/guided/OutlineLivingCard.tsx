import GuideHint from "@/components/onboarding/GuideHint";
import { completeGuide } from "@/stores/onboarding";
/**
 * 章节活文档卡 — 引导式创建的核心结构化卡片。
 *
 * 永远渲染自草稿当前状态(draft.chapters),时间线中多张 outline 卡实例
 * 显示的都是最新数据(旧实例由 GuidedMessageList 折叠为存根)。
 * 章节行:序号 pill + 标题 + 单行描述 + 生成状态 chip;点行展开手风琴
 * 显示知识点列表,每个知识点可编辑学习要求，明确保存或取消。
 */

import { useState } from "react";
import type { FC } from "react";

import PressButton from "@/components/ui/PressButton";
import { goalMemoryKey, readGoalMemory, writeGoalMemory } from "@/utils/goalConversationMemory";
import Spinner from "@/components/Spinner";
import { IconChevron, IconKpNote, IconOutline, IconRetry } from "@/components/guided/icons";
import type { GuidedDraft, GuidedDraftChapter, GuidedKpStatus } from "@/types/guidedOutline";

const KP_STATUS_LABEL: Record<GuidedKpStatus, string> = {
  pending: "待生成",
  queued: "等待中",
  processing: "生成中",
  completed: "",
  failed: "失败",
};

interface Props {
  draft: GuidedDraft;
  onKpNote: (kpId: string, note: string) => Promise<void>;
  onRetry: (chapterIndex?: number) => Promise<void>;
  busy: boolean;
  /** 紧凑模式: 隐藏卡头(主题/深度), 供确认卡内嵌使用(外部已分节展示) */
  compact?: boolean;
  readOnly?: boolean;
}

const OutlineLivingCard: FC<Props> = ({
  draft,
  onKpNote,
  onRetry,
  busy,
  compact = false,
  readOnly = false,
}) => {
  const memoryKey = goalMemoryKey(draft.id, "chapters");
  const [expanded, setExpanded] = useState<Set<number>>(
    () => new Set(readGoalMemory<number[]>(memoryKey, [])),
  );
  const chapters = draft.chapters ?? [];

  const depthLabel =
    draft.depth_options?.find((o) => o.depth_type === draft.depth_type)?.label ?? null;

  const genChip = (() => {
    switch (draft.generation_status) {
      case "awaiting_confirmation":
        return { label: "待确认", status: "idle" as const };
      case "generating":
        return { label: "生成中…", status: "generating" as const };
      case "revising":
        return { label: "修订中…", status: "generating" as const };
      case "completed":
        return { label: "已完成", status: "completed" as const };
      case "failed":
        return { label: "生成失败", status: "failed" as const };
      default:
        return null;
    }
  })();

  const toggleChapter = (index: number) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      writeGoalMemory(memoryKey, [...next]);
      return next;
    });
  };

  return (
    <div className={`go-card go-outline-card${compact ? " compact" : ""}`}>
      {!compact && (
        <div className="go-outline-head">
          <div className="go-outline-title">
            <span className="go-outline-icon">
              <IconOutline size={17} />
            </span>
            <span className="go-outline-domain">{draft.domain || "学习方案"}</span>
          </div>
          <div className="go-outline-meta">
            {depthLabel && <span className="go-meta-chip">{depthLabel}</span>}
            {genChip && (
              <span className={`go-status-chip`} data-status={genChip.status}>
                {genChip.label}
              </span>
            )}
          </div>
        </div>
      )}

      {chapters.length === 0 && draft.generation_status === "failed" && (
        <div className="go-outline-empty">
          <span>章节暂未生成成功</span>
          <PressButton className="go-retry-btn" disabled={busy} onClick={() => void onRetry()}>
            <IconRetry size={14} />
            重试
          </PressButton>
        </div>
      )}

      {draft.generation_status === "awaiting_confirmation" && !readOnly && (
        <div className="go-generation-confirm">
          <p>章节已准备好，继续生成知识点。</p>
          <PressButton className="btn-primary" disabled={busy} onClick={() => void onRetry()}>
            确认并生成知识点
          </PressButton>
        </div>
      )}

      {chapters.map((ch) => (
        <ChapterRow
          key={ch.index}
          chapter={ch}
          expanded={expanded.has(ch.index)}
          busy={busy}
          readOnly={readOnly}
          onToggle={() => toggleChapter(ch.index)}
          onKpNote={onKpNote}
          onRetry={onRetry}
        />
      ))}
    </div>
  );
};

interface ChapterRowProps {
  chapter: GuidedDraftChapter;
  expanded: boolean;
  busy: boolean;
  readOnly: boolean;
  onToggle: () => void;
  onKpNote: (kpId: string, note: string) => Promise<void>;
  onRetry: (chapterIndex?: number) => Promise<void>;
}

const ChapterRow: FC<ChapterRowProps> = ({
  chapter,
  expanded,
  busy,
  onToggle,
  readOnly,
  onKpNote,
  onRetry,
}) => {
  const kpCount = chapter.knowledge_points.length;
  return (
    <div className={`go-chapter${expanded ? " expanded" : ""}`}>
      <PressButton className="go-chapter-row" onClick={onToggle}>
        <span className="go-chapter-idx">第{chapter.index + 1}章</span>
        <span className="go-chapter-main">
          <span className="go-chapter-title">{chapter.title}</span>
          <span className="go-chapter-sub">
            <span className="go-chapter-desc">{chapter.description}</span>
            <span className="go-chapter-chip" data-status={chapter.kp_status}>
              {chapter.kp_status === "processing" || chapter.kp_status === "queued" ? (
                <>
                  <Spinner size="xs" /> {KP_STATUS_LABEL[chapter.kp_status]}
                </>
              ) : chapter.kp_status === "completed" ? (
                `${kpCount} 个知识点`
              ) : (
                KP_STATUS_LABEL[chapter.kp_status]
              )}
            </span>
          </span>
        </span>
        <span className="go-chapter-chevron" aria-hidden>
          <IconChevron size={16} />
        </span>
      </PressButton>

      {chapter.kp_status === "failed" && !expanded && !readOnly && (
        <PressButton
          className="go-retry-btn"
          disabled={busy}
          onClick={() => void onRetry(chapter.index)}
        >
          重新生成本章
        </PressButton>
      )}
      {expanded && (
        <div className="go-chapter-body">
          <GuideHint
            id="kp-requirements"
            title="知识点要求"
            enabled={!readOnly && !busy && kpCount > 0}
            target='[data-guide="kp-requirements"]'
          >
            可以为这个知识点补充学习重点和举例要求。
          </GuideHint>
          {chapter.kp_status === "failed" && (
            <div className="go-chapter-error">
              <span>这一章暂未生成成功，其他章节已保留。</span>
              <PressButton
                className="go-retry-btn"
                disabled={busy}
                onClick={() => void onRetry(chapter.index)}
              >
                <IconRetry size={14} />
                重试
              </PressButton>
            </div>
          )}
          {chapter.knowledge_points.map((kp) => (
            <KpRow key={kp.id} kp={kp} busy={busy} readOnly={readOnly} onKpNote={onKpNote} />
          ))}
          {chapter.kp_status !== "failed" && kpCount === 0 && (
            <div className="go-kp-empty">
              {chapter.kp_status === "pending" ? "确认章节后生成知识点" : "知识点生成中…"}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

interface KpRowProps {
  readOnly: boolean;
  kp: GuidedDraftChapter["knowledge_points"][number];
  busy: boolean;
  onKpNote: (kpId: string, note: string) => Promise<void>;
}

const KpRow: FC<KpRowProps> = ({ kp, busy, readOnly, onKpNote }) => {
  const [noteOpen, setNoteOpen] = useState(false);
  const [noteDraft, setNoteDraft] = useState(kp.user_note ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const existing = (kp.user_note ?? "").trim();

  // 只在明确保存时提交；失败保留编辑内容。
  const saveNote = async () => {
    setError("");
    const next = noteDraft.trim();
    if (next === existing) {
      setNoteOpen(false);
      return;
    }
    setSaving(true);
    try {
      await onKpNote(kp.id, next);
      setNoteOpen(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "未保存，请重试。输入已保留。");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="go-kp-row">
      <div className="go-kp-line">
        <span className="go-kp-main">
          <span className="go-kp-title">{kp.title}</span>
          {kp.user_note && <span className="go-kp-wish">{kp.user_note}</span>}
        </span>
        {!readOnly && (
          <PressButton
            data-guide="kp-requirements"
            className={`go-kp-act${kp.user_note ? " has" : ""}`}
            aria-label={kp.user_note ? "修改对这个知识点的期望" : "写下对这个知识点的期望"}
            disabled={busy || saving}
            onClick={() => {
              setError("");
              completeGuide("kp-requirements");
              setNoteDraft(kp.user_note ?? "");
              setNoteOpen((v) => !v);
            }}
          >
            <IconKpNote size={15} />
            <span>学习要求</span>
          </PressButton>
        )}
      </div>
      {noteOpen && (
        <div className="go-kp-note">
          <textarea
            value={noteDraft}
            maxLength={200}
            rows={2}
            placeholder="你的期望: 讲多深、多举什么例子、强调什么…"
            onChange={(e) => setNoteDraft(e.target.value)}
            disabled={saving || busy}
          />
          <div className="go-edit-actions">
            <PressButton
              className="btn-primary"
              disabled={saving || busy}
              onClick={() => void saveNote()}
            >
              保存要求
            </PressButton>
            <PressButton
              className="go-retry-btn"
              disabled={saving}
              onClick={() => {
                setNoteDraft(existing);
                setNoteOpen(false);
              }}
            >
              取消
            </PressButton>
          </div>
          {error && (
            <p role="alert" className="go-save-error">
              {error}
            </p>
          )}
        </div>
      )}
    </div>
  );
};

export default OutlineLivingCard;
