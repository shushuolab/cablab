import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import Spinner from "@/components/Spinner";
import AlertDialog from "@/components/AlertDialog";
import MarkdownText from "@/components/MarkdownText";
import AIGeneratedNotice from "./AIGeneratedNotice";
import MaterialIssues from "@/components/materials/MaterialIssues";
import { BlockEditor, ScopeView } from "@/components/materials/MaterialEditor";
import {
  SourceIcon,
  SourceTable,
  MaterialButton,
  TextButton,
} from "@/components/materials/MaterialUi";
import { isRunning } from "@/components/materials/materialLabels";
import { usePageViewport } from "@/hooks/usePageViewport";
import { useToastStore } from "@/stores/toast";
import { FILE_TYPE_LABELS } from "@/utils/fileFormat";
import * as service from "@/services/learningMaterials";
import * as attachments from "@/services/chatAttachments";
import type {
  MaterialBlock,
  MaterialDetail,
  MaterialWorkspace,
} from "@/services/learningMaterials";
import type { MaterialEntry, MaterialReference } from "./chatAttachmentContext";
import "@/styles/learning-materials.css";
import "@/styles/material-flow.css";

interface Props {
  path: string;
  files: attachments.ChatAttachment[];
  initialView?: MaterialEntry;
  initialWorkspace?: MaterialWorkspace;
  workspaceRevision?: number;
  onWorkspaceChange?: (workspace: MaterialWorkspace) => void;
  forGoal?: boolean;
  onAdd?: () => void;
  initialId?: string;
  intendedFileIds?: string[];
  embedded?: boolean;
  onClose: () => void;
  onFilesChange: () => Promise<void>;
  onCommitted: (conversation: unknown) => void;
  onUpload?: (files: File[], forGoal?: boolean, replaceMaterialId?: string) => Promise<void>;
  onDiscuss?: (reference: MaterialReference) => void;
  onPlan?: () => void;
}
type View =
  | "library"
  | "overview"
  | "issues"
  | "reader"
  | "settings"
  | "scope"
  | "edit"
  | "original"
  | "web";

/** One library and one reader. Every lasting change belongs to the goal's pending plan. */
export default function LearningMaterials({
  path,
  files,
  initialView,
  initialId,
  initialWorkspace,
  workspaceRevision,
  onWorkspaceChange,
  forGoal,
  onAdd,
  intendedFileIds = [],
  embedded,
  onClose,
  onFilesChange,
  onCommitted,
  onUpload,
  onDiscuss,
  onPlan,
}: Props) {
  const entryView: View =
    initialView === "web"
      ? "web"
      : initialId
        ? initialView === "issues" || initialView === "settings" || initialView === "reader"
          ? initialView
          : "overview"
        : "library";
  const [view, setView] = useState<View>(entryView);
  const [entryKey, setEntryKey] = useState(0);
  const nextEntryKey = useRef(0);
  const history = useRef<{ view: View; key: number }[]>([]);
  const [targetId, setTargetId] = useState(initialId);
  const [modeOpen, setModeOpen] = useState(false);
  const [opening, setOpening] = useState(!!initialId);
  const [workspace, setWorkspace] = useState<MaterialWorkspace | null>(initialWorkspace ?? null);
  const creating = path.includes("/guided/");
  const [document, setDocument] = useState<MaterialDetail | null>(null);
  const [temporary, setTemporary] = useState<attachments.AttachmentDetail | null>(null);
  const [section, setSection] = useState<{ title: string; text: string } | null>(null);
  const [page, setPage] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [roleOpen, setRoleOpen] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const viewport = usePageViewport();
  const [scopeBlock, setScopeBlock] = useState<MaterialBlock | null>(null);
  const [scopeIds, setScopeIds] = useState<string[]>([]);
  const [scopeTargets, setScopeTargets] = useState<string[]>([]);
  const [editing, setEditing] = useState<MaterialBlock | null>(null);
  const [issueSnapshot, setIssueSnapshot] = useState<MaterialBlock[]>([]);
  const [expandedIssues, setExpandedIssues] = useState<Set<string>>(() => new Set());
  const [leaveEdit, setLeaveEdit] = useState(false);
  const [removeOpen, setRemoveOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [note, setNote] = useState("");
  const [scopeReturn, setScopeReturn] = useState<"settings" | "edit">("settings");
  const [url, setUrl] = useState("");
  const [replacing, setReplacing] = useState<string>();
  const input = useRef<HTMLInputElement>(null);
  const flight = useRef(false),
    alive = useRef(true),
    initialized = useRef(false);
  const showToast = useToastStore((s) => s.showToast);
  const refreshSequence = useRef(0);
  const refresh = useCallback(async () => {
    const sequence = ++refreshSequence.current;
    const next = await service.workspace(path);
    if (alive.current && sequence === refreshSequence.current) {
      setWorkspace(next);
      onWorkspaceChange?.(next);
    }
    return next;
  }, [path, onWorkspaceChange]);
  async function act(work: () => Promise<void>) {
    if (flight.current) return;
    flight.current = true;
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (e) {
      if (alive.current) setError(await service.errorMessage(e));
    } finally {
      // Keep the previous action locked while its destination and status settle.
      await new Promise((resolve) => setTimeout(resolve, 180));
      flight.current = false;
      if (alive.current) setBusy(false);
    }
  }
  function navigate(next: View) {
    if (next !== view) {
      history.current.push({ view, key: entryKey });
      setEntryKey(++nextEntryKey.current);
    }
    if (next === "issues" && document)
      setIssueSnapshot((previous) => [
        ...previous,
        ...document.blocks.filter(
          (block) =>
            block.status === "needs_input" && !previous.some((item) => item.id === block.id),
        ),
      ]);
    setError("");
    setView(next);
  }
  async function open(
    id: string,
    current?: MaterialWorkspace,
    destination: View = "overview",
    initial = false,
  ) {
    const ws = current ?? workspace;
    const material = ws?.materials.find((m) => m.id === id || m.attachment_id === id);
    setPage(0);
    setTargetId(id);
    setSection(null);
    setEditing(null);
    setExpandedIssues(new Set());
    setIssueSnapshot([]);
    setDocument(null);
    setTemporary(null);
    setOpening(true);
    if (initial) setView(destination);
    else navigate(destination);
    try {
      if (material) {
        const version =
          initialView === "reader" && material.published_selected
            ? (material.published_revision ?? undefined)
            : undefined;
        const next = await service.detail(path, material.id, version);
        if (!alive.current) return;
        setDocument(next);
        setIssueSnapshot(next.blocks.filter((block) => block.status === "needs_input"));
        setTemporary(null);
      } else {
        const next = await attachments.attachmentDetail(path, id);
        if (!alive.current) return;
        setTemporary(next);
        setNote(next.user_note ?? "");
        setDocument(null);
      }
    } finally {
      if (alive.current) setOpening(false);
    }
  }
  useEffect(() => {
    alive.current = true;
    void refresh()
      .then(async (next) => {
        if (!initialized.current && initialId) {
          initialized.current = true;
          await open(initialId, next, entryView, true);
        }
      })
      .catch(async (e) => {
        if (alive.current) {
          setError(await service.errorMessage(e));
          setUnavailable(true);
          if (initialId && files.some((f) => f.id === initialId))
            await open(initialId, undefined, entryView, true);
        }
      });
    return () => {
      alive.current = false;
    };
    // Initial navigation belongs to this mounted library, not each refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refresh, workspaceRevision]);
  const processing = workspace?.materials.some(isRunning) ?? false;
  useEffect(() => {
    if (!processing) return;
    let pending = false;
    const timer = setInterval(() => {
      if (pending) return;
      pending = true;
      void refresh()
        .catch(() => {})
        .finally(() => {
          pending = false;
        });
    }, 2000);
    return () => clearInterval(timer);
  }, [processing, refresh]);
  useEffect(() => {
    if (!temporary?.sections.length || temporary.status !== "ready") return;
    let cancelled = false;
    void attachments
      .attachmentSection(path, temporary.id, temporary.sections[page]!.index)
      .then((next) => {
        if (!cancelled) setSection(next);
      })
      .catch(async (e) => {
        if (!cancelled) setError(await service.errorMessage(e));
      });
    return () => {
      cancelled = true;
    };
  }, [path, temporary, page]);
  const material = workspace?.materials.find((m) => m.id === document?.id);
  const temporaryStatus = files.find((file) => file.id === temporary?.id)?.status;
  useEffect(() => {
    if (!temporary || !temporaryStatus || temporary.status === temporaryStatus) return;
    let cancelled = false;
    void attachments
      .attachmentDetail(path, temporary.id)
      .then((next) => {
        if (!cancelled) setTemporary(next);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [path, temporary, temporaryStatus]);
  useEffect(() => {
    if (
      !document ||
      document.viewing_version !== undefined ||
      material?.status !== "review" ||
      document.status === "review"
    )
      return;
    let cancelled = false;
    void service
      .detail(path, document.id)
      .then((next) => {
        if (!cancelled) setDocument(next);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [path, document, material?.status]);
  const block = document?.blocks[page];
  const total = document?.blocks.length ?? temporary?.sections.length ?? 0;
  const title =
    document?.title ??
    temporary?.filename ??
    workspace?.materials.find((item) => item.id === targetId || item.attachment_id === targetId)
      ?.title ??
    "资料";
  const current = workspace?.materials.filter((m) => m.selected || m.published_selected) ?? [];
  const activeCount = current.filter((m) => m.published_selected).length;
  const looseFiles = files.filter(
    (f) => f.status !== "deleted" && !current.some((m) => m.attachment_id === f.id),
  );
  const selectedCount = workspace?.materials.filter((m) => m.selected).length ?? 0;
  function plan() {
    onPlan?.();
    onClose();
  }
  async function update(patch: Parameters<typeof service.update>[2]) {
    if (!document) return;
    const next = await service.update(path, document, patch);
    setDocument(next);
    await refresh();
    showToast(creating ? "已更新学习资料，创建时生效" : "已加入调整方案，确认后生效");
  }
  async function beginManual(targetId = block?.id) {
    if (!document) return;
    const draft = await service.detail(path, document.id);
    const target = draft.blocks.find((b) => b.id === targetId) ?? draft.blocks[0];
    if (!target) return;
    setDocument(draft);
    setPage(draft.blocks.findIndex((item) => item.id === target.id));
    setEditing(structuredClone(target));
    navigate("edit");
  }
  async function adopt(id: string) {
    const ws = await refresh();
    const existing = ws.materials.find((m) => m.attachment_id === id);
    if (existing) await service.update(path, existing, { selected: true });
    else
      await service.adopt(
        path,
        ws.revision,
        ws.mode,
        [{ attachment_id: id, role: "reference" }],
        replacing,
      );
    setReplacing(undefined);
    await refresh();
    showToast("已加入目标方案，处理完成后可确认");
  }
  function discuss(intent: MaterialReference["intent"], target = block) {
    if (!document || !onDiscuss) return;
    onDiscuss({
      materialId: document.id,
      title,
      blockIds: target ? [target.id] : [],
      text: target
        ? `${target.origin}\n${target.text}${target.cells.length ? "\n" + target.cells.map((row) => row.join("\t")).join("\n") : ""}`
        : title,
      intent,
    });
  }
  function back(discard = false) {
    setError("");
    if (
      !discard &&
      view === "edit" &&
      editing &&
      JSON.stringify(editing) !== JSON.stringify(block)
    ) {
      setLeaveEdit(true);
      return;
    }
    const previous = history.current.pop();
    if (previous) {
      setEntryKey(previous.key);
      setView(previous.view);
    } else onClose();
  }
  const pendingNotice = !creating && workspace?.dirty && (
    <PressButton className="mf-pending" onClick={plan}>
      <UIIcon name="clock" width="18" />
      <span>
        有待应用的修改<small>确认前继续使用当前版本</small>
      </span>
      <span className="mf-inline-action">查看方案</span>
      <UIIcon name="next" width="16" />
    </PressButton>
  );
  const libraryContent = (
    <>
      <p className="mf-caption">
        {activeCount
          ? `${activeCount} 份资料用于后续学习`
          : selectedCount
            ? `${selectedCount} 份资料待确认`
            : "添加资料，辅助这个目标的学习"}
      </p>
      {current.map((m) => (
        <div className="mf-file-group" key={m.id}>
          <PressButton
            className="mf-file-row"
            onClick={() => void act(() => open(m.id))}
            disabled={busy}
          >
            <SourceIcon type={m.file_type} />
            <span className="mf-file-copy">
              <strong>{m.title}</strong>
              <small>
                {FILE_TYPE_LABELS[m.file_type] ?? m.file_type}
                {m.page_count ? ` · ${m.page_count} 页` : ""}
                {isRunning(m) ? " · 正在准备学习内容" : ""}
              </small>
            </span>
            {isRunning(m) ? (
              <Spinner size="xs" />
            ) : (
              <span className="mf-state">
                {!m.selected
                  ? "将停止使用"
                  : m.published_revision === m.revision
                    ? "已生效"
                    : m.status === "failed" || m.status === "cancelled"
                      ? "处理未完成"
                      : "待确认"}
              </span>
            )}
            <UIIcon name="next" width="16" />
          </PressButton>
          {(m.status === "failed" || m.status === "cancelled") && (
            <div className="mf-local-error">
              <p>{m.error_message || "处理已中断，已完成内容保留"}</p>
              <TextButton
                disabled={busy}
                onClick={() =>
                  void act(async () => {
                    await service.retry(path, m);
                    await refresh();
                  })
                }
              >
                重新处理
              </TextButton>
            </div>
          )}
          {isRunning(m) && (
            <TextButton
              className="mf-cancel-task"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  await service.cancel(path, m);
                  await refresh();
                })
              }
            >
              暂停处理
            </TextButton>
          )}
        </div>
      ))}
      {embedded && onAdd && (
        <PressButton className="mf-add" onClick={onAdd} disabled={busy}>
          <UIIcon name="plus" width="19" />
          添加资料
        </PressButton>
      )}
      {embedded && (
        <PressButton
          className="mf-range-row"
          disabled={busy || !workspace}
          onClick={() => setModeOpen(true)}
        >
          <strong>内容范围</strong>
          <span>{workspace?.mode === "materials" ? "仅限资料" : "以资料为主，可补充解释"}</span>
          <UIIcon name="next" width="16" />
        </PressButton>
      )}
      {pendingNotice}
      {looseFiles.length > 0 && (
        <section className="mf-temporary">
          <h3>其他资料</h3>
          {looseFiles.map((f) => (
            <PressButton
              className="mf-file-row"
              key={f.id}
              disabled={busy}
              onClick={() => void act(() => open(f.id))}
            >
              <SourceIcon type={f.file_type} />
              <span className="mf-file-copy">
                <strong>{f.filename}</strong>
                <small>
                  {intendedFileIds.includes(f.id) ? "待用于本目标 · " : "仅当前对话 · "}
                  {f.status === "ready"
                    ? "已读取"
                    : f.status === "failed"
                      ? "读取失败"
                      : "正在读取"}
                </small>
              </span>
              <UIIcon name="next" width="16" />
            </PressButton>
          ))}
        </section>
      )}
      {workspace?.runtime_issues?.map((issue) => (
        <div className="mf-local-error" key={`${issue.kp_id}:${issue.target}`}>
          <strong>
            {issue.kp_title} · {issue.target}
          </strong>
          <p>{issue.message}</p>
        </div>
      ))}
    </>
  );
  let content: ReactNode;
  if (view === "library") content = libraryContent;
  else if (view === "overview")
    content = (
      <>
        <div className="mf-document-head">
          <SourceIcon type={document?.file_type ?? temporary?.file_type ?? "file"} />
          <div>
            <h3>{title}</h3>
            <p>
              {document
                ? `${document.page_count ? `${document.page_count} 页 · ` : ""}${document.role === "primary" ? "主要依据" : "补充参考"}`
                : temporary?.status === "failed"
                  ? "读取失败"
                  : temporary?.status === "ready"
                    ? "已读取"
                    : "正在读取"}
            </p>
          </div>
        </div>
        {temporary?.truncated && (
          <p className="mf-local-error">
            文件仅读取了部分内容，无法作为完整学习资料使用，请更换文件。
          </p>
        )}
        {document && document.blocks.some((item) => item.status === "needs_input") && (
          <PressButton
            className="mf-issue-banner"
            disabled={busy}
            onClick={() => navigate("issues")}
          >
            <UIIcon name="warning" width="20" />
            <span>
              {document.blocks.filter((item) => item.status === "needs_input").length}{" "}
              处资料问题待处理
            </span>
            <UIIcon name="next" width="16" />
          </PressButton>
        )}
        {document && isRunning(document) && (
          <p className="mf-caption">
            <Spinner size="xs" />
            正在整理学习内容
          </p>
        )}
        {document && (document.status === "failed" || document.status === "cancelled") && (
          <div className="mf-local-error">
            <p>{document.error_message || "资料尚未处理完成"}</p>
            <TextButton
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  await service.retry(path, document);
                  await open(document.id, await refresh(), "overview", true);
                })
              }
            >
              重新处理
            </TextButton>
          </div>
        )}
        {document?.status === "review" &&
          !document.blocks.some((item) => item.status === "ready") &&
          !document.blocks.some((item) => item.status === "needs_input") && (
            <p className="mf-local-error">
              暂无可用于学习的内容，可更新文件或在使用设置中停止使用。
            </p>
          )}
        {document && document.blocks.some((item) => item.status === "excluded") && (
          <p className="mf-caption">
            {document.blocks.filter((item) => item.status === "excluded").length}{" "}
            段内容暂不用于学习，原文已保留。
          </p>
        )}
        <section className="mf-group">
          <PressButton
            className="mf-setting-row"
            disabled={busy || (!document && !temporary)}
            onClick={() => navigate("reader")}
          >
            <UIIcon name="book" width="20" />
            <span>阅读资料</span>
            <UIIcon name="next" width="16" />
          </PressButton>
          <PressButton
            className="mf-setting-row"
            disabled={busy || (!document && !temporary)}
            onClick={() => {
              navigate("settings");
            }}
          >
            <UIIcon name="settings" width="20" />
            <span>使用设置</span>
            <UIIcon name="next" width="16" />
          </PressButton>
        </section>
        <p className="mf-caption">
          {creating
            ? "资料与使用设置将在创建目标时生效。"
            : "资料调整会先加入方案，确认后用于后续学习。"}
        </p>
      </>
    );
  else if (view === "issues" && document)
    content = (
      <>
        <div className="mf-document-head">
          <SourceIcon type={document.file_type} />
          <div>
            <h3>{document.title}</h3>
            <p>{document.blocks.filter((item) => item.status === "needs_input").length} 处待处理</p>
          </div>
        </div>
        <MaterialIssues
          blocks={document.blocks}
          initialIssues={issueSnapshot}
          expanded={expandedIssues}
          onToggle={(id) =>
            setExpandedIssues((previous) => {
              const next = new Set(previous);
              if (next.has(id)) next.delete(id);
              else next.add(id);
              return next;
            })
          }
          busy={busy || !["review", "failed", "cancelled"].includes(document.status)}
          onRead={(target) => {
            setPage(document.blocks.findIndex((item) => item.id === target.id));
            navigate("reader");
          }}
          onEdit={(target) => void act(() => beginManual(target.id))}
          onAssist={onDiscuss ? (target) => discuss("revise", target) : undefined}
          onExclude={(target) =>
            void act(async () => {
              await update({
                blocks: document.blocks.map((item) =>
                  item.id === target.id ? { ...item, status: "excluded" as const } : item,
                ),
              });
            })
          }
        />
      </>
    );
  else if (view === "reader")
    content = (
      <>
        <p className="mf-reader-location">
          {block?.origin ??
            section?.title ??
            (temporary
              ? intendedFileIds.includes(temporary.id)
                ? "待用于本目标"
                : "仅当前对话"
              : "资料正文")}
          {total > 0 && (
            <span>
              {page + 1} / {total}
            </span>
          )}
        </p>
        {(block?.status === "needs_input" || block?.status === "excluded") && (
          <p className="mf-reader-status" role="note">
            <UIIcon name="warning" width="16" />
            {block.status === "needs_input" ? "此段内容待核对" : "此段暂不用于学习"}
          </p>
        )}
        {document ? (
          block ? (
            <article className="mf-reading">
              <h2>{block.title}</h2>
              <MarkdownText content={block.text} />
              <SourceTable cells={block.cells} />
              {block.provenance === "user" && <p className="mf-caption">用户修订 · 原文保留</p>}
            </article>
          ) : (
            <p className="mf-empty">
              {material && isRunning(material)
                ? "正在准备正文，可以返回对话继续讨论。"
                : "暂无可读内容"}
            </p>
          )
        ) : (
          temporary && (
            <article className="mf-reading">
              {temporary.status === "failed" ? (
                <div className="mf-local-error">
                  <strong>读取失败</strong>
                  <p>{temporary.error_message}</p>
                  <TextButton
                    disabled={busy || temporary.read_only}
                    onClick={() =>
                      void act(async () => {
                        await attachments.retryAttachment(path, temporary.id);
                        await onFilesChange();
                        setTemporary(await attachments.attachmentDetail(path, temporary.id));
                      })
                    }
                  >
                    重新读取
                  </TextButton>
                </div>
              ) : temporary.status !== "ready" ? (
                <p className="mf-caption">
                  <Spinner size="sm" /> 正在读取，可以继续对话
                </p>
              ) : section ? (
                <>
                  <h2>{section.title}</h2>
                  <MarkdownText content={section.text} />
                </>
              ) : temporary.sections.length ? (
                <Spinner size="sm" />
              ) : (
                <>
                  <h2>内容摘要</h2>
                  {temporary.digest && <AIGeneratedNotice />}
                  <MarkdownText content={temporary.digest ?? "暂无可读正文"} />
                </>
              )}
              {temporary.truncated && (
                <p className="mf-local-error">仅读取了部分内容，无法作为完整资料使用。</p>
              )}
            </article>
          )
        )}
        {document &&
          document.viewing_version !== undefined &&
          material?.revision !== document.viewing_version && (
            <p className="mf-caption">正在阅读已生效版本，待应用的修订保留在方案中。</p>
          )}
        {document &&
          document.viewing_version === undefined &&
          document.published_revision !== document.revision && (
            <p className="mf-caption">
              {creating ? "将用于这个目标的学习" : "待应用修订 · 确认前继续使用已生效内容"}
            </p>
          )}
      </>
    );
  else if (view === "settings" && document && workspace)
    content = (
      <>
        <div className="mf-document-head">
          <SourceIcon type={document.file_type} />
          <div>
            <h3>{title}</h3>
            <p>
              {creating
                ? "将用于本目标"
                : !material?.selected
                  ? material?.published_selected
                    ? "待停止使用"
                    : "未用于本目标"
                  : !material?.published_selected ||
                      material.revision !== material.published_revision
                    ? "待确认"
                    : "已生效"}
            </p>
          </div>
        </div>
        <section className="mf-group">
          <PressButton className="mf-setting-row" disabled={busy} onClick={() => setRoleOpen(true)}>
            <span>资料用途</span>
            <small>{material?.role === "primary" ? "主要依据" : "补充参考"}</small>
            <UIIcon name="next" width="16" />
          </PressButton>
          <p className="mf-caption">主要依据在关联的知识点范围内优先使用。</p>
          <PressButton
            className="mf-setting-row"
            disabled={busy || !document.blocks.length}
            onClick={() =>
              void act(async () => {
                const draft = await service.detail(path, document.id);
                setDocument(draft);
                const b = draft.blocks.find((b) => b.id === block?.id) ?? draft.blocks[0]!;
                setScopeReturn("settings");
                setScopeBlock(b);
                setScopeIds(b.kp_ids);
                setScopeTargets(b.target_names);
                navigate("scope");
              })
            }
          >
            <span>适用知识点</span>
            <small>自动关联 · {new Set(document.blocks.flatMap((b) => b.kp_ids)).size} 个</small>
            <UIIcon name="next" width="16" />
          </PressButton>
        </section>
        <section className="mf-group">
          {["更新文件", "修订内容", "查看原文"].map((label) => (
            <PressButton
              key={label}
              className="mf-setting-row"
              onClick={() => {
                if (label === "更新文件") {
                  setReplacing(document.id);
                  input.current?.click();
                } else if (label === "修订内容") discuss("revise");
                else navigate("original");
              }}
              disabled={busy}
            >
              <span>{label}</span>
              <UIIcon name="next" width="16" />
            </PressButton>
          ))}
        </section>
        {block && (
          <TextButton disabled={busy} onClick={() => void act(() => beginManual())}>
            手动修订当前段落
          </TextButton>
        )}
        <p className="mf-settings-note">
          {creating ? "设置将在创建目标时生效。" : "调整会先加入方案，确认后生效。"}
        </p>
        {material?.selected ? (
          <TextButton className="mf-danger" disabled={busy} onClick={() => setRemoveOpen(true)}>
            停止用于本目标
          </TextButton>
        ) : (
          <MaterialButton
            disabled={busy}
            onClick={() =>
              void act(async () => {
                await update({ selected: true });
                if (initialId) onClose();
                else {
                  history.current = [];
                  setView("library");
                }
                onCommitted(undefined);
              })
            }
          >
            用于本目标
          </MaterialButton>
        )}
      </>
    );
  else if (view === "scope" && scopeBlock && workspace)
    content = (
      <ScopeView
        workspace={workspace}
        block={scopeBlock}
        ids={scopeIds}
        targets={scopeTargets}
        busy={busy}
        onIds={setScopeIds}
        onTargets={setScopeTargets}
      />
    );
  else if (view === "edit" && document && workspace && editing)
    content = (
      <BlockEditor
        detail={document}
        workspace={workspace}
        block={editing}
        busy={busy}
        onChange={setEditing}
        onReset={() => block && setEditing(structuredClone(block))}
        onOriginal={() => navigate("original")}
        onScope={() => {
          setScopeReturn("edit");
          setScopeBlock(editing);
          setScopeIds(editing.kp_ids);
          setScopeTargets(editing.target_names);
          navigate("scope");
        }}
      />
    );
  else if (view === "settings" && temporary)
    content = (
      <>
        <div className="mf-document-head">
          <SourceIcon type={temporary.file_type} />
          <div>
            <h3>{temporary.filename}</h3>
            <p>{intendedFileIds.includes(temporary.id) ? "待用于本目标" : "仅当前对话"}</p>
          </div>
        </div>
        <label className="mf-note-label">
          补充说明
          <textarea
            rows={3}
            maxLength={200}
            value={note}
            disabled={busy || temporary.read_only}
            onChange={(e) => setNote(e.target.value)}
            placeholder="说明希望重点关注的内容"
          />
        </label>
        <MaterialButton
          secondary
          disabled={busy || temporary.read_only || note.trim() === (temporary.user_note ?? "")}
          onClick={() =>
            void act(async () => {
              setTemporary(await attachments.saveAttachmentNote(path, temporary.id, note.trim()));
              await onFilesChange();
            })
          }
        >
          保存说明
        </MaterialButton>
        {!temporary.read_only && (
          <TextButton className="mf-danger" disabled={busy} onClick={() => setDeleteOpen(true)}>
            删除附件
          </TextButton>
        )}
      </>
    );
  else if (view === "original" && document)
    content = (
      <div className="mf-reading">
        <p className="mf-caption">原始提取内容 · 修订不会覆盖原文</p>
        {document.sources.map((s) => (
          <section key={s.id}>
            <p className="mf-caption">{s.origin}</p>
            <MarkdownText content={s.text} />
            <SourceTable cells={s.cells} />
          </section>
        ))}
      </div>
    );
  else if (view === "web")
    content = (
      <div className="mf-web">
        <label>
          网页链接
          <input
            type="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="粘贴公开网页链接"
            disabled={busy}
          />
        </label>
        <p className="mf-caption">读取当前页面正文，登录或付费内容可上传文字文件。</p>
      </div>
    );

  let footer: ReactNode;
  if (view === "issues" && document)
    footer = (
      <MaterialButton onClick={() => back()} disabled={busy}>
        {document.blocks.some((item) => item.status === "needs_input")
          ? initialId && entryView === "issues"
            ? "返回确认页"
            : "返回资料"
          : "完成处理"}
      </MaterialButton>
    );
  if (view === "reader" && ((document && onDiscuss) || total > 1))
    footer = (
      <>
        {document && onDiscuss && (
          <MaterialButton secondary disabled={busy || !block} onClick={() => discuss("discuss")}>
            引用这段提问
          </MaterialButton>
        )}
        {total > 1 && (
          <div className="mf-pagination">
            <PressButton
              aria-label="上一段"
              disabled={busy || page === 0}
              onClick={() => {
                setSection(null);
                setPage((v) => v - 1);
              }}
            >
              <UIIcon name="back" />
            </PressButton>
            <span>
              {page + 1} / {total}
            </span>
            <PressButton
              aria-label="下一段"
              disabled={busy || page >= total - 1}
              onClick={() => {
                setSection(null);
                setPage((v) => v + 1);
              }}
            >
              <UIIcon name="next" />
            </PressButton>
          </div>
        )}
      </>
    );
  if (
    view === "settings" &&
    workspace &&
    temporary?.status === "ready" &&
    !intendedFileIds.includes(temporary.id) &&
    !temporary.truncated
  )
    footer = (
      <MaterialButton
        disabled={busy}
        onClick={() =>
          void act(async () => {
            await adopt(temporary.id);
            onClose();
          })
        }
      >
        用于目标学习
      </MaterialButton>
    );
  if (view === "scope")
    footer = (
      <MaterialButton
        disabled={busy}
        onClick={() =>
          void act(async () => {
            if (!document || !scopeBlock) return;
            if (scopeReturn === "edit" && editing) {
              setEditing({ ...editing, kp_ids: scopeIds, target_names: scopeTargets });
              back();
              return;
            }
            await update({
              blocks: document.blocks.map((b) =>
                b.id === scopeBlock.id ? { ...b, kp_ids: scopeIds, target_names: scopeTargets } : b,
              ),
            });
            back();
          })
        }
      >
        {creating ? "保存设置" : "加入调整方案"}
      </MaterialButton>
    );
  if (view === "edit")
    footer = (
      <MaterialButton
        disabled={busy}
        onClick={() =>
          void act(async () => {
            if (!document || !editing) return;
            await update({
              blocks: document.blocks.map((b) => (b.id === editing.id ? editing : b)),
            });
            setEditing(null);
            back(true);
          })
        }
      >
        {creating ? "保存修订" : "加入调整方案"}
      </MaterialButton>
    );
  if (view === "web")
    footer = (
      <MaterialButton
        disabled={busy || !/^https?:\/\//i.test(url.trim())}
        onClick={() =>
          void act(async () => {
            const file = await service.importLink(path, url.trim());
            await onFilesChange();
            if (forGoal || embedded || creating || replacing) await adopt(file.id);
            await refresh();
            onClose();
          })
        }
      >
        {busy ? "正在读取…" : "读取网页"}
      </MaterialButton>
    );
  const heading =
    view === "library"
      ? "学习资料"
      : view === "overview"
        ? "资料操作"
        : view === "issues"
          ? "处理资料问题"
          : view === "settings"
            ? "使用设置"
            : view === "scope"
              ? "适用知识点"
              : view === "edit"
                ? "修订内容"
                : view === "original"
                  ? "原文"
                  : view === "web"
                    ? "添加网页"
                    : title.replace(/\.(pdf|docx|xlsx|txt)$/i, "");
  const body = (
    <div className={`material-body mf-body mf-view-${view}`}>
      {error && (
        <div className="mf-local-error" role="alert">
          {error}
          <TextButton
            disabled={busy}
            onClick={() =>
              void act(async () => {
                const current = await refresh();
                if (targetId) await open(targetId, current, view, true);
              })
            }
          >
            重试
          </TextButton>
        </div>
      )}
      {opening || (!workspace && !temporary && !unavailable && !error) ? (
        <div className="mf-empty">
          <Spinner size="sm" />
          正在加载资料
        </div>
      ) : (
        content
      )}
    </div>
  );
  // A list entry owns a persistent page. Its action sheet is a child, not a
  // replacement for the list; closing it restores the same node and scroll.
  const hasLibrary = entryView === "library";
  const libraryBody = (
    <div
      className="material-body mf-body mf-view-library"
      inert={embedded && view !== "library"}
      aria-hidden={embedded && view !== "library" ? true : undefined}
    >
      {view === "library" && error && (
        <div className="mf-local-error" role="alert">
          {error}
          <TextButton
            disabled={busy}
            onClick={() =>
              void act(async () => {
                await refresh();
              })
            }
          >
            重试
          </TextButton>
        </div>
      )}
      {!workspace && !unavailable && !error ? (
        <div className="mf-empty">
          <Spinner size="sm" />
          正在加载资料
        </div>
      ) : (
        libraryContent
      )}
    </div>
  );
  return (
    <>
      {hasLibrary &&
        (embedded ? (
          libraryBody
        ) : (
          <BottomSheet
            key="library"
            title="学习资料"
            onClose={onClose}
            onBack={onClose}
            presentation="page"
            showClose={false}
            pending={busy}
            inactive={view !== "library"}
            className="material-page mf-page mf-library-page"
            backdropStyle={viewport}
          >
            {libraryBody}
          </BottomSheet>
        ))}
      {(!hasLibrary || view !== "library") && (
        <BottomSheet
          key="detail"
          scrollKey={view === "reader" ? `${entryKey}:${page}` : entryKey}
          title={heading}
          onClose={() => back()}
          onBack={() => back()}
          presentation={view === "overview" ? "sheet" : "page"}
          showClose={view === "overview"}
          pending={busy || opening}
          className="material-page mf-page"
          backdropStyle={viewport}
          footer={footer ? <div className="material-footer mf-footer">{footer}</div> : undefined}
        >
          {body}
        </BottomSheet>
      )}
      <input
        ref={input}
        type="file"
        accept=".pdf,.docx,.xlsx,.txt"
        hidden
        multiple={!replacing}
        onChange={(e) => {
          const chosen = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (chosen.length)
            void act(async () => {
              await onUpload?.(chosen, true, replacing);
              await onFilesChange();
              await refresh();
              setReplacing(undefined);
              if (initialId) onClose();
              else {
                history.current = [];
                setView("library");
              }
            });
        }}
      />
      {modeOpen && embedded && (
        <BottomSheet title="内容范围" onClose={() => setModeOpen(false)} pending={busy}>
          <div className="mf-picker">
            {(["topic", "materials"] as const).map((mode) => (
              <PressButton
                className="mf-setting-row"
                key={mode}
                disabled={busy || (mode === "materials" && !selectedCount)}
                aria-pressed={workspace?.mode === mode}
                onClick={() =>
                  void act(async () => {
                    const current = await refresh();
                    setWorkspace(await service.setMode(path, current.revision, mode));
                    setModeOpen(false);
                  })
                }
              >
                <span>{mode === "materials" ? "仅限资料" : "以资料为主，可补充解释"}</span>
                {workspace?.mode === mode && <UIIcon name="check" width="18" />}
              </PressButton>
            ))}
            {error && (
              <p className="mf-local-error" role="alert">
                {error}
              </p>
            )}
          </div>
        </BottomSheet>
      )}
      {roleOpen && (
        <BottomSheet title="资料用途" onClose={() => setRoleOpen(false)} pending={busy}>
          <div className="mf-picker">
            {(["primary", "reference"] as const).map((role) => (
              <PressButton
                key={role}
                className="mf-setting-row"
                aria-pressed={material?.role === role}
                disabled={busy}
                onClick={() =>
                  void act(async () => {
                    await update({ role });
                    setRoleOpen(false);
                  })
                }
              >
                <span>{role === "primary" ? "主要依据" : "补充参考"}</span>
                {material?.role === role && <UIIcon name="check" width="18" />}
              </PressButton>
            ))}
            {error && (
              <p className="mf-local-error" role="alert">
                {error}
              </p>
            )}
          </div>
        </BottomSheet>
      )}
      <AlertDialog
        open={deleteOpen}
        title="删除附件？"
        description="删除后，当前对话将无法再读取这份附件。"
        confirmText="删除"
        cancelText="取消"
        variant="danger"
        pending={busy}
        onCancel={() => setDeleteOpen(false)}
        onConfirm={() => {
          setDeleteOpen(false);
          void act(async () => {
            if (!temporary) return;
            await attachments.deleteAttachment(path, temporary.id);
            await onFilesChange();
            setTemporary(null);
            if (initialId) onClose();
            else {
              history.current = [];
              setView("library");
            }
          });
        }}
      />
      <AlertDialog
        open={leaveEdit}
        title="放弃这次修订？"
        description="尚未加入方案的内容将丢失，之前的修改会保留。"
        confirmText="放弃修订"
        cancelText="继续编辑"
        onCancel={() => setLeaveEdit(false)}
        onConfirm={() => {
          setLeaveEdit(false);
          setEditing(null);
          back(true);
        }}
      />
      <AlertDialog
        open={removeOpen}
        title="停止用于本目标？"
        description={
          creating
            ? "这份资料将不再用于新目标，原文件仍保留在对话中。"
            : "加入调整方案，确认后停止用于后续学习。已有学习记录保留。"
        }
        confirmText={creating ? "停止使用" : "加入方案"}
        cancelText="取消"
        onCancel={() => setRemoveOpen(false)}
        onConfirm={() => {
          setRemoveOpen(false);
          void act(async () => {
            await update({ selected: false });
            if (initialId) onClose();
            else {
              history.current = [];
              setView("library");
            }
            onCommitted(undefined);
          });
        }}
      />
    </>
  );
}
