import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import UIIcon from "@/components/ui/UIIcon";
import PressButton from "@/components/ui/PressButton";
import Spinner from "@/components/Spinner";
import { useToastStore } from "@/stores/toast";
import { createUuid } from "@/utils/uuid";
import { goalMemoryKey, readGoalMemory, writeGoalMemory } from "@/utils/goalConversationMemory";
import { usePageViewport } from "@/hooks/usePageViewport";
import { useMaterialRevision } from "@/hooks/useMaterialRevision";
import { useLocation, useNavigate } from "react-router-dom";
import { SuggestionView } from "@/components/materials/MaterialEditor";
import { MaterialButton, TextButton } from "@/components/materials/MaterialUi";
import type { MaterialWorkspace } from "@/services/learningMaterials";
import type { MaterialEntry, MaterialReference } from "./chatAttachmentContext";
import { formatFileSize, FILE_TYPE_LABELS } from "@/utils/fileFormat";
import * as api from "@/services/chatAttachments";
import * as materials from "@/services/learningMaterials";
import { materialReferencePrefix } from "@/utils/materialReference";
import LearningMaterials from "./LearningMaterials";
import { ChatAttachmentContext, useChatAttachments } from "./chatAttachmentContext";

const processing = (file: api.ChatAttachment) =>
  file.status === "parsing" || file.status === "digesting";
const statusText = (file: api.ChatAttachment) =>
  file.status === "ready"
    ? "已读取"
    : file.status === "failed"
      ? "读取失败"
      : file.status === "deleted"
        ? "已删除"
        : "正在读取";

interface Props {
  scope: api.AttachmentScope;
  ownerId: string | null;
  disabled?: boolean;
  resetKey?: number;
  onConversation?: (conversation: unknown) => void;
  onBusyChange?: (busy: boolean) => void;
  onRefresh?: () => void | Promise<void>;
  positionSeconds?: () => number;
  autoAdoptReady?: boolean;
  children: ReactNode;
}

export function ChatAttachmentProvider(props: Props) {
  return <AttachmentSession key={`${props.scope}:${props.ownerId}`} {...props} />;
}

function AttachmentSession({
  scope,
  ownerId,
  disabled = false,
  resetKey,
  onConversation,
  onBusyChange,
  onRefresh,
  positionSeconds,
  autoAdoptReady = true,
  children,
}: Props) {
  const path = ownerId ? api.attachmentPath(scope, ownerId) : null;
  const [files, setFiles] = useState<api.ChatAttachment[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(true);
  const [workspace, setWorkspace] = useState<MaterialWorkspace | null>(null);
  const [reference, setReference] = useState<MaterialReference | null>(null);
  const revision = useMaterialRevision(
    path,
    goalMemoryKey(ownerId ?? "pending", "material-revision"),
  );
  const suggestion = revision.preview;
  const [materialBusy, setMaterialBusy] = useState(false);
  const [materialError, setMaterialError] = useState("");
  const navigate = useNavigate();
  const location = useLocation();
  useEffect(() => {
    if (scope === "edit" && location.state?.materialReference) {
      const timer = setTimeout(() => {
        setReference(location.state.materialReference as MaterialReference);
        navigate(location.pathname, { replace: true, state: null });
      }, 0);
      return () => clearTimeout(timer);
    }
  }, [scope, location.state, location.pathname, navigate]);
  const viewport = usePageViewport();
  const wantedKey = goalMemoryKey(ownerId ?? "pending", "material-intents");
  const [wanted, setWanted] = useState<Record<string, string | null>>(() =>
    readGoalMemory(wantedKey, {}),
  );
  const adopting = useRef(false);
  const attempted = useRef(new Set<string>());
  const materialCount = workspace?.materials.filter((item) => item.published_selected).length ?? 0;
  const [pending, setPending] = useState(false);
  const [pendingIds, setPendingIds] = useState<string[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const [materialsOpen, setMaterialsOpen] = useState<MaterialEntry | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [planRequest, setPlanRequest] = useState(0);
  const full = files.filter((file) => !file.read_only && file.status !== "deleted").length >= 10;
  const [addingForGoal, setAddingForGoal] = useState(scope === "guided");
  const fileInput = useRef<HTMLInputElement>(null);
  const beforeDiscuss = useRef<(() => void) | undefined>(undefined);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  const refreshVersion = useRef(0);
  const materialVersion = useRef(0);
  const busyCallback = useRef(onBusyChange);
  useEffect(() => {
    busyCallback.current = onBusyChange;
  }, [onBusyChange]);
  useEffect(
    () => () => {
      if (inFlight.current) busyCallback.current?.(false);
    },
    [],
  );
  const toast = useToastStore((s) => s.showToast);
  const refresh = useCallback(async () => {
    if (!path) return;
    const version = ++refreshVersion.current;
    const next = await api.listAttachments(path);
    if (mounted.current && refreshVersion.current === version) setFiles(next);
  }, [path]);
  const refreshMaterials = useCallback(async () => {
    if (!path) return;
    const version = ++materialVersion.current;
    const workspace = await materials.workspace(path);
    if (mounted.current && materialVersion.current === version) {
      setWorkspace(workspace);
    }
  }, [path]);
  useEffect(() => {
    mounted.current = true;
    void refreshMaterials().catch(() => {});
    void refresh()
      .catch(() => {})
      .finally(() => {
        if (mounted.current) setLoadingFiles(false);
      });
    return () => {
      mounted.current = false;
      refreshVersion.current += 1;
      materialVersion.current += 1;
    };
  }, [refresh, refreshMaterials, resetKey]);
  const hasProcessing = files.some(processing);
  useEffect(() => {
    if (!hasProcessing) return;
    let polling = false;
    const timer = window.setInterval(() => {
      if (polling) return;
      polling = true;
      void refresh()
        .catch(() => {})
        .finally(() => {
          polling = false;
        });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [hasProcessing, refresh]);

  function addMaterials(forGoal = scope === "guided") {
    setAddingForGoal(forGoal);
    setAddOpen(true);
  }

  async function upload(
    selected: File[],
    forGoal = scope === "guided",
    replaceMaterialId?: string,
  ) {
    if (!path || disabled || inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    const accepted: File[] = [];
    const count = files.filter((f) => !f.read_only && f.status !== "deleted").length;
    for (const file of selected) {
      if (count + accepted.length >= 10) {
        toast("本次对话最多上传 10 个文件");
        break;
      }
      const extension = file.name.split(".").pop()?.toLowerCase();
      if (!extension || !["pdf", "docx", "xlsx", "txt"].includes(extension)) {
        toast(`《${file.name}》格式暂不支持，请选择 PDF、Word、Excel 或 TXT`);
        continue;
      }
      if (!file.size || file.size > 10 * 1024 * 1024) {
        toast(!file.size ? `《${file.name}》是空文件` : `《${file.name}》超过 10MB 上限`);
        continue;
      }
      accepted.push(file);
    }
    const ids: string[] = [];
    try {
      for (const file of accepted) {
        if (mounted.current) setUploading(file.name);
        try {
          const row = await api.uploadAttachment(path, file);
          ids.push(row.id);
          if (forGoal)
            setWanted((prev) => {
              const next = { ...prev, [row.id]: replaceMaterialId ?? null };
              writeGoalMemory(wantedKey, next);
              return next;
            });
          if (mounted.current) setFiles((prev) => [...prev.filter((f) => f.id !== row.id), row]);
        } catch (e) {
          if (mounted.current) toast(e instanceof Error ? e.message : "附件上传失败，请重试");
        }
      }
      if (!ids.length) return;
      if (mounted.current) {
        setPendingIds(ids);
        setUploading(null);
        onBusyChange?.(true);
      }
      const result = await api.notifyAttachments(path, createUuid(), ids, positionSeconds?.());
      if (mounted.current) {
        setFiles(result.files);
        onConversation?.(result.conversation);
      }
    } catch (e) {
      if (mounted.current) toast(e instanceof Error ? e.message : "AI 暂未完成回复，附件已保留");
      if (mounted.current) {
        try {
          await onRefresh?.();
        } catch {
          /* The original error is already visible. */
        }
      }
    } finally {
      inFlight.current = false;
      if (mounted.current) {
        setPending(false);
        setPendingIds([]);
        setUploading(null);
        onBusyChange?.(false);
        void refresh().catch(() => {});
      }
    }
  }

  useEffect(() => {
    if (!path || !workspace || pending || disabled || adopting.current || !autoAdoptReady) return;
    const candidates = files.filter(
      (f) =>
        f.status === "ready" &&
        !f.truncated &&
        (scope === "guided" || f.id in wanted) &&
        !attempted.current.has(f.id) &&
        !workspace.materials.some((m) => m.attachment_id === f.id),
    );
    if (!candidates.length) return;
    adopting.current = true;
    candidates.forEach((f) => attempted.current.add(f.id));
    void (async () => {
      try {
        for (const f of candidates) {
          const ws = await materials.workspace(path);
          await materials.adopt(
            path,
            ws.revision,
            ws.mode,
            [{ attachment_id: f.id, role: scope === "guided" ? "primary" : "reference" }],
            wanted[f.id] ?? undefined,
          );
        }
        if (mounted.current) {
          setMaterialError("");
          await refreshMaterials();
        }
      } catch (e) {
        if (mounted.current) setMaterialError(await materials.errorMessage(e));
      } finally {
        adopting.current = false;
      }
    })();
  }, [path, workspace, pending, disabled, scope, files, wanted, refreshMaterials, autoAdoptReady]);
  const materialRunning = workspace?.materials.some(
    (m) => m.status === "queued" || m.status === "processing",
  );
  useEffect(() => {
    if (!materialRunning) return;
    let reading = false;
    const timer = setInterval(() => {
      if (reading) return;
      reading = true;
      void refreshMaterials()
        .catch(() => {})
        .finally(() => {
          reading = false;
        });
    }, 2000);
    return () => clearInterval(timer);
  }, [materialRunning, refreshMaterials]);
  function open(id?: string) {
    beforeDiscuss.current = undefined;
    setOpenId(id ?? null);
    setMaterialsOpen("purpose");
  }
  function goPlan() {
    setMaterialsOpen(null);
    setPlanRequest((value) => value + 1);
    if (workspace?.outline_id && scope !== "edit")
      navigate(`/outlines/${workspace.outline_id}/knowledge-points`);
    else {
      void Promise.resolve(onRefresh?.()).catch(() => {});
    }
  }
  async function sendReference(message: string) {
    if (!reference || reference.intent !== "revise" || !path) return false;
    if (materialBusy || !revision.start(reference, message)) {
      const error = new Error("已有资料修订正在处理，可以先继续对话。");
      toast(error.message);
      throw error;
    }
    setReference(null);
    return true;
  }
  return (
    <ChatAttachmentContext.Provider
      value={{
        files,
        busy: pending || materialBusy || revision.busy,
        revision: revision.job,
        backgroundRevision: revision.background,
        openRevision: revision.open,
        retryRevision: revision.retry,
        clearRevision: revision.clear,
        pendingIds,
        loading: loadingFiles || !path,
        materialCount,
        intendedFileIds: files.filter((f) => scope === "guided" || f.id in wanted).map((f) => f.id),
        workspace,
        path,
        reference,
        planRequest,
        finishPlanRequest: () => setPlanRequest(0),
        setReference,
        awaitingMaterials: files.some(
          (f) =>
            f.status === "ready" &&
            !f.truncated &&
            (scope === "guided" || f.id in wanted) &&
            !workspace?.materials.some((m) => m.attachment_id === f.id),
        ),
        refreshMaterials,
        refreshFiles: refresh,
        prepareMaterials: async (revision) => {
          if (path) {
            await materials.review(path, revision);
            await refreshMaterials();
          }
        },
        sendReference,
        acceptProposals: async (id, ids) => {
          if (!path || materialBusy) return;
          setMaterialBusy(true);
          try {
            const current = await materials.detail(path, id);
            await materials.acceptProposals(path, current, ids);
            await refreshMaterials();
            await onRefresh?.();
          } catch (e) {
            toast(await materials.errorMessage(e));
          } finally {
            setMaterialBusy(false);
          }
        },
        adoptFile: async (id) => {
          if (!path || adopting.current) return;
          adopting.current = true;
          try {
            const ws = await materials.workspace(path);
            const existing = ws.materials.find((m) => m.attachment_id === id);
            if (existing) await materials.update(path, existing, { selected: true });
            else
              await materials.adopt(path, ws.revision, ws.mode, [
                { attachment_id: id, role: "reference" },
              ]);
            await refreshMaterials();
            toast("已加入目标方案，确认后用于后续学习");
            await onRefresh?.();
          } catch (e) {
            toast(await materials.errorMessage(e));
          } finally {
            adopting.current = false;
          }
        },
        upload,
        addMaterials,
        setMaterialMode: async (mode) => {
          if (!path || materialBusy) return;
          setMaterialBusy(true);
          try {
            const current = await materials.workspace(path);
            setWorkspace(await materials.setMode(path, current.revision, mode));
          } finally {
            setMaterialBusy(false);
          }
        },
        open,
        openMaterials: (view = "purpose", id, onDiscuss) => {
          beforeDiscuss.current = onDiscuss;
          setOpenId(id ?? null);
          setMaterialsOpen(view);
        },
      }}
    >
      {children}
      <input
        ref={fileInput}
        type="file"
        accept=".pdf,.docx,.xlsx,.txt"
        multiple
        hidden
        onChange={(event) => {
          const selected = Array.from(event.target.files ?? []);
          event.target.value = "";
          if (selected.length) void upload(selected, addingForGoal);
        }}
      />
      {addOpen && (
        <BottomSheet title="添加资料" onClose={() => setAddOpen(false)}>
          <div className="chat-add-actions">
            <PressButton
              className="chat-add-action"
              disabled={pending || materialBusy || full}
              onClick={() => {
                setAddOpen(false);
                fileInput.current?.click();
              }}
            >
              <UIIcon name="file" />
              <span>
                上传文件<small>{full ? "已达 10 份资料上限" : "PDF、Word、Excel、TXT"}</small>
              </span>
              <UIIcon name="next" width="16" />
            </PressButton>
            <PressButton
              className="chat-add-action"
              disabled={pending || materialBusy || full}
              onClick={() => {
                setAddOpen(false);
                setOpenId(null);
                setMaterialsOpen("web");
              }}
            >
              <UIIcon name="link" />
              <span>
                添加网页<small>{full ? "已达 10 份资料上限" : "粘贴公开网页链接"}</small>
              </span>
              <UIIcon name="next" width="16" />
            </PressButton>
          </div>
        </BottomSheet>
      )}
      {materialError && (
        <div className="mf-adoption-error" role="alert">
          {materialError}
          <TextButton onClick={() => open()}>查看资料</TextButton>
        </div>
      )}
      {materialsOpen && path && (
        <LearningMaterials
          key={`${materialsOpen}:${openId}`}
          path={path}
          files={files}
          initialView={materialsOpen}
          initialId={openId ?? undefined}
          initialWorkspace={workspace ?? undefined}
          workspaceRevision={workspace?.revision}
          onWorkspaceChange={setWorkspace}
          forGoal={addingForGoal}
          intendedFileIds={files
            .filter((f) => scope === "guided" || f.id in wanted)
            .map((f) => f.id)}
          onClose={() => {
            setMaterialsOpen(null);
            void refreshMaterials().catch(() => {});
            void Promise.resolve(onRefresh?.()).catch(() => {});
          }}
          onFilesChange={refresh}
          onUpload={upload}
          onAdd={() => addMaterials(true)}
          onDiscuss={(next) => {
            beforeDiscuss.current?.();
            beforeDiscuss.current = undefined;
            setReference(next);
            setMaterialsOpen(null);
          }}
          onPlan={goPlan}
          onCommitted={(conversation) => {
            void refreshMaterials().catch(() => {});
            if (conversation) onConversation?.(conversation);
            void Promise.resolve(onRefresh?.()).catch(() => {});
          }}
        />
      )}
      {suggestion && (
        <BottomSheet
          title="修订预览"
          onClose={revision.closePreview}
          pending={materialBusy}
          presentation="page"
          className="material-page mf-page"
          backdropStyle={viewport}
          footer={
            <div className="material-footer">
              <MaterialButton
                disabled={materialBusy || suggestion.turn.status !== "ready"}
                onClick={async () => {
                  if (!path || materialBusy) return;
                  setMaterialBusy(true);
                  try {
                    const latest = await materials.detail(path, suggestion.detail.id);
                    await materials.acceptSuggestion(path, latest, suggestion.turn.id);
                    revision.clear();
                    await refreshMaterials();
                    toast(
                      scope === "guided"
                        ? "已保存资料修订，创建时生效"
                        : "已加入调整方案，确认后生效",
                    );
                  } catch (e) {
                    toast(await materials.errorMessage(e));
                  } finally {
                    setMaterialBusy(false);
                  }
                }}
              >
                {scope === "guided" ? "保存修订" : "加入调整方案"}
              </MaterialButton>
              <TextButton disabled={materialBusy} onClick={revision.clear}>
                暂不采用
              </TextButton>
            </div>
          }
        >
          <div className="material-body mf-body">
            <SuggestionView suggestion={suggestion.turn} detail={suggestion.detail} />
          </div>
        </BottomSheet>
      )}
      {uploading && (
        <div className="attachment-upload-status" role="status">
          <Spinner size="xs" />
          正在上传《{uploading}》
        </div>
      )}
    </ChatAttachmentContext.Provider>
  );
}

function AttachmentRow({ file, onOpen }: { file: api.ChatAttachment; onOpen: () => void }) {
  const controller = useChatAttachments();
  const material = controller?.workspace?.materials.find(
    (m) => m.attachment_id === file.id && (m.selected || m.published_selected),
  );
  return (
    <PressButton
      type="button"
      className="attachment-row"
      onClick={onOpen}
      disabled={file.status === "deleted"}
    >
      <span className="attachment-icon">
        <UIIcon name="file" width="20" height="20" />
      </span>
      <span className="attachment-copy">
        <strong>{file.filename}</strong>
        <span>
          {FILE_TYPE_LABELS[file.file_type] ?? file.file_type.toUpperCase()} ·{" "}
          {formatFileSize(file.size_bytes)}
          {material
            ? material.published_selected
              ? " · 用于本目标"
              : " · 待确认用于本目标"
            : controller?.intendedFileIds.includes(file.id)
              ? " · 待用于本目标"
              : " · 仅当前对话"}
        </span>
      </span>
      <span className={`attachment-status attachment-status--${file.status}`}>
        {processing(file) && <Spinner size="xs" />}
        {statusText(file)}
      </span>
    </PressButton>
  );
}

export function AttachmentBatch({ ids }: { ids?: string[] | null }) {
  const controller = useChatAttachments();
  if (!controller || !ids?.length) return null;
  return (
    <div className="attachment-batch" aria-label="消息附件">
      {ids.slice(0, 3).map((id) => {
        const file = controller.files.find((f) => f.id === id);
        return file ? (
          <div key={id} className="mf-message-file">
            <AttachmentRow file={file} onOpen={() => controller.open(id)} />
            {file.status === "ready" &&
              !file.read_only &&
              !file.truncated &&
              controller.workspace &&
              !controller.path?.includes("/guided/") &&
              !controller.workspace.materials.some(
                (m) => m.attachment_id === id && (m.selected || m.published_selected),
              ) && (
                <TextButton
                  className="mf-adopt-inline"
                  disabled={controller.busy}
                  onClick={() => void controller.adoptFile(id)}
                >
                  用于目标学习
                </TextButton>
              )}
            {file.status === "failed" && (
              <div className="mf-local-error">
                <p>{file.error_message || "读取未完成，可重新读取或更换文件"}</p>
                <TextButton
                  disabled={controller.busy || file.read_only}
                  onClick={() => void controller.open(id)}
                >
                  查看并重试
                </TextButton>
              </div>
            )}
          </div>
        ) : (
          <div key={id} className="attachment-unavailable">
            {controller.loading ? "正在加载附件…" : "附件不可用"}
          </div>
        );
      })}
      {ids.length > 3 && (
        <PressButton
          type="button"
          className="ui-text-button attachment-more"
          onClick={() => controller.open()}
        >
          查看全部 {ids.length} 个附件
        </PressButton>
      )}
    </div>
  );
}

/** Show the uploaded batch immediately while its AI reply is still in flight. */
export function PendingAttachmentMessage({ sentIds = [] }: { sentIds?: string[] }) {
  const controller = useChatAttachments();
  const ids = controller?.pendingIds.filter((id) => !sentIds.includes(id)) ?? [];
  if (!ids.length) return null;
  return (
    <div className="attachment-pending">
      <div className="attachment-pending-bubble">上传了 {ids.length} 个文件</div>
      <AttachmentBatch ids={ids} />
    </div>
  );
}

/** Header entry shared by goal chat and local learning conversations. */
export function ChatMaterialsButton() {
  const controller = useChatAttachments();
  if (!controller) return null;
  return (
    <PressButton
      className="mf-header-action"
      aria-label="查看资料"
      disabled={controller.loading}
      onClick={() => {
        controller.open();
      }}
    >
      资料
    </PressButton>
  );
}

/** The composer only shows an explicit source reference, never another library toolbar. */
export function AttachmentShelf({ maxLength = 2000 }: { maxLength?: number }) {
  const controller = useChatAttachments();
  const reference = controller?.reference;
  const revision = controller?.revision;
  const [editingQuote, setEditingQuote] = useState(false);
  const [quote, setQuote] = useState("");
  const viewport = usePageViewport();
  if (!reference && !revision) return null;
  const tooLong = materialReferencePrefix(reference).length >= maxLength;
  return (
    <>
      {revision && (
        <section className="mf-revision-status" aria-label="资料修订状态">
          <div className="mf-revision-heading" role="status">
            {revision.status === "generating" && <Spinner size="xs" />}
            <strong>
              {revision.status === "generating"
                ? "正在生成修订建议"
                : revision.status === "ready"
                  ? "修订建议已生成"
                  : "修订暂未完成"}
            </strong>
          </div>
          <p className="mf-caption">{revision.reference.title}</p>
          <p className="mf-revision-message">{revision.message}</p>
          {revision.status === "failed" && <p role="alert">{revision.error}</p>}
          <div className="mf-revision-actions">
            {revision.status === "generating" ? (
              revision.background ? (
                <span className="mf-caption">正在后台处理，可以继续对话</span>
              ) : (
                <TextButton onClick={controller?.backgroundRevision}>稍后查看</TextButton>
              )
            ) : (
              <>
                <TextButton
                  onClick={() =>
                    void (revision.status === "ready"
                      ? controller?.openRevision?.()
                      : controller?.retryRevision?.())
                  }
                >
                  {revision.status === "ready" ? "查看修订建议" : "重试"}
                </TextButton>
                <TextButton onClick={controller?.clearRevision}>放弃修订</TextButton>
              </>
            )}
          </div>
        </section>
      )}
      {reference && (
        <div className="mf-composer-reference">
          <UIIcon name="book" width="16" />
          <span>
            {reference.intent === "revise" ? "修订" : "引用"} · {reference.title}
          </span>
          {reference.intent === "discuss" && (
            <TextButton
              onClick={() => {
                setQuote(reference.text);
                setEditingQuote(true);
              }}
            >
              查看引用
            </TextButton>
          )}
          <PressButton aria-label="取消引用资料" onClick={() => controller?.setReference(null)}>
            <UIIcon name="close" width="16" />
          </PressButton>
        </div>
      )}
      {tooLong && reference?.intent === "discuss" && (
        <p className="mf-reference-error" role="alert">
          引用内容过长，请在“查看引用”中选取要提问的段落。
        </p>
      )}
      {editingQuote && reference && (
        <BottomSheet
          title="引用内容"
          onClose={() => setEditingQuote(false)}
          presentation="page"
          className="material-page mf-page"
          backdropStyle={viewport}
          footer={
            <div className="material-footer mf-footer">
              <MaterialButton
                disabled={
                  !quote.trim() ||
                  materialReferencePrefix({ ...reference, text: quote }).length >= maxLength
                }
                onClick={() => {
                  controller?.setReference({ ...reference, text: quote.trim() });
                  setEditingQuote(false);
                }}
              >
                使用这段引用
              </MaterialButton>
            </div>
          }
        >
          <div className="material-body mf-body">
            <p className="mf-caption">以下内容会随问题一起发送，可选择需要讨论的段落。</p>
            <textarea
              className="mf-quote-editor"
              aria-label="引用内容"
              value={quote}
              onChange={(e) => setQuote(e.target.value)}
            />
            <p className="mf-caption">{quote.length} 字</p>
          </div>
        </BottomSheet>
      )}
    </>
  );
}
