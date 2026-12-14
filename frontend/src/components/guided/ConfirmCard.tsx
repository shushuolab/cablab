import { useEffect, useLayoutEffect, useRef, useState, type FC } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import PressButton from "@/components/ui/PressButton";
import UIIcon from "@/components/ui/UIIcon";
import Spinner from "@/components/Spinner";
import { usePageViewport } from "@/hooks/usePageViewport";
import { MaterialButton, SourceIcon } from "@/components/materials/MaterialUi";
import { useChatAttachments } from "@/components/common/chatAttachmentContext";
import { errorMessage } from "@/services/learningMaterials";
import type { GuidedDraft, GuidedEditSummary } from "@/types/guidedOutline";
import type { LearningMode } from "@/types/outline";
import GoalPlanDetails from "./GoalPlanDetails";
import "@/styles/material-flow.css";

interface Props {
  draft: GuidedDraft;
  mode?: "create" | "edit";
  readOnly?: boolean;
  editSummary?: GuidedEditSummary;
  committing: boolean;
  busy: boolean;
  onCommit: () => Promise<void>;
  onSaveLearningMode?: (mode: LearningMode) => Promise<void>;
  onSavePreferences: (prefs: {
    style_tags: string[];
    style_note: string | null;
    general_notes: string[];
  }) => Promise<void>;
  onKpNote: (kpId: string, note: string) => Promise<void>;
  onRetry: (chapterIndex?: number) => Promise<void>;
}
const LEARNING_MODES: { value: LearningMode; label: string; description: string }[] = [
  { value: "question_first", label: "先练后学", description: "先做题，需要时查看知识卡。" },
  {
    value: "knowledge_first",
    label: "先学后练",
    description: "新学和重新学习时，先看知识卡，再做题。复习仍先答题。",
  },
];
const changeLabels: Record<string, string> = {
  added: "新增",
  removed: "移除",
  restored: "恢复",
  modified: "调整",
};

/** One confirmation owns the sources, learning content and schedule for the goal. */
const ConfirmCard: FC<Props> = ({
  draft,
  mode = "create",
  readOnly = false,
  editSummary,
  committing,
  busy,
  onCommit,
  onSaveLearningMode,
}) => {
  const controller = useChatAttachments();
  const viewport = usePageViewport();
  const workspace = controller?.workspace;
  const [view, setView] = useState<"plan" | "confirm" | null>(null);
  const [modeOpen, setModeOpen] = useState(false);
  const [orderOpen, setOrderOpen] = useState(false);
  const [orderSaving, setOrderSaving] = useState(false);
  const [orderError, setOrderError] = useState("");
  const orderFlight = useRef(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [appliedRevision, setAppliedRevision] = useState<string>();
  const reviewed = useRef<{ workspace?: number; draft?: number }>({});
  const flight = useRef(false);
  const editing = mode === "edit";
  const points = (draft.chapters ?? []).flatMap((chapter) => chapter.knowledge_points);
  const selected = workspace?.materials.filter((material) => material.selected) ?? [];
  // A saved materials-only mode still needs an escape when its last source is deselected.
  const showMaterialRange = selected.length > 0 || workspace?.mode === "materials";
  const changed =
    workspace?.materials.filter((material) => material.revision !== material.published_revision) ??
    [];
  const changes = editSummary
    ? Object.entries(editSummary.changes).filter(([, names]) => names.length)
    : [];
  const hasChanges = !editing || changes.length > 0 || workspace?.dirty;
  const ready =
    draft.generation_status === "completed" &&
    (editing || ((draft.daily_minutes ?? 0) > 0 && (draft.initial_question_count ?? 0) > 0));
  const issueCount = selected.reduce((count, material) => count + material.issue_count, 0);
  const issueMaterial = selected.find((material) => material.issue_count > 0);
  const failedMaterial = selected.find(
    (material) => material.status === "failed" || material.status === "cancelled",
  );
  const unboundMaterial = selected.find(
    (material) =>
      material.status === "review" &&
      material.role === "primary" &&
      Array.isArray(material.bindings) &&
      !material.bindings.some((block) => block.status === "ready" && block.kp_ids.length > 0),
  );
  const unusableMaterial = selected.find(
    (material) =>
      material.status === "review" &&
      Array.isArray(material.bindings) &&
      !material.bindings.some((block) => block.status === "ready"),
  );
  const preparing = selected.some(
    (material) => material.status === "queued" || material.status === "processing",
  );
  const proposalCount = selected.reduce(
    (count, material) => count + material.proposals.filter((proposal) => !proposal.accepted).length,
    0,
  );
  const intended = controller?.intendedFileIds ?? [];
  const pendingFiles =
    controller?.files.filter(
      (file) =>
        intended.includes(file.id) &&
        file.status !== "deleted" &&
        !workspace?.materials.some((material) => material.attachment_id === file.id),
    ) ?? [];
  const waitingForFiles =
    !!controller?.awaitingMaterials ||
    (controller?.files.some(
      (file) =>
        intended.includes(file.id) && (file.status === "parsing" || file.status === "digesting"),
    ) ??
      false);
  const blockedFiles =
    controller?.files.filter(
      (file) =>
        intended.includes(file.id) &&
        file.status !== "deleted" &&
        (file.status === "failed" || file.truncated),
    ) ?? [];
  const range = workspace?.mode === "materials" ? "仅限资料" : "以资料为主，可补充解释";
  const loadingMaterials = !!controller && (!workspace || controller.loading);
  const revisionKey = `${draft.revision}:${workspace?.revision ?? "none"}`;
  const alreadyApplied = appliedRevision === revisionKey;
  const locked =
    busy ||
    saving ||
    orderSaving ||
    committing ||
    alreadyApplied ||
    loadingMaterials ||
    !!controller?.busy;
  const learningMode = draft.learning_mode ?? "question_first";
  const learningModeLabel = LEARNING_MODES.find((mode) => mode.value === learningMode)!.label;

  async function saveOrder(mode: LearningMode) {
    if (orderFlight.current || locked || !onSaveLearningMode || editing || readOnly) return;
    if (mode === learningMode) {
      setOrderOpen(false);
      return;
    }
    orderFlight.current = true;
    setOrderSaving(true);
    setOrderError("");
    try {
      await onSaveLearningMode(mode);
      setOrderOpen(false);
    } catch {
      setOrderError("学习顺序未保存，请重试。");
    } finally {
      orderFlight.current = false;
      setOrderSaving(false);
    }
  }
  const label = editing ? "应用修改" : "创建目标";
  const needsSource = !selected.length && workspace?.mode === "materials";
  const primaryLabel = loadingMaterials
    ? "正在加载学习资料…"
    : blockedFiles.length
      ? "处理资料文件"
      : issueCount
        ? `处理 ${issueCount} 处资料问题`
        : failedMaterial
          ? "处理未完成资料"
          : unusableMaterial
            ? "处理不可用资料"
            : unboundMaterial
              ? "设置资料使用范围"
              : needsSource
                ? "添加学习资料"
                : waitingForFiles
                  ? "正在读取资料…"
                  : preparing
                    ? "正在整理资料…"
                    : label;
  const openMaterial = (entry: "purpose" | "issues" | "settings", id: string) =>
    controller?.openMaterials(entry, id, () => setView(null));
  useLayoutEffect(() => {
    if (view === "confirm")
      reviewed.current = { workspace: workspace?.revision, draft: draft.revision };
  }, [view, workspace?.revision, draft.revision]);
  useEffect(() => {
    const request = controller?.planRequest ?? 0;
    if (request > 0 && !readOnly && ready) {
      const frame = requestAnimationFrame(() => {
        setView("confirm");
        controller?.finishPlanRequest?.();
      });
      return () => cancelAnimationFrame(frame);
    }
  }, [controller, readOnly, ready]);
  async function confirm() {
    if (flight.current || locked || !ready) return;
    flight.current = true;
    setSaving(true);
    setError("");
    try {
      if (draft.revision !== reviewed.current.draft)
        throw new Error("学习方案已更新，请检查当前内容后再次确认。");
      if (workspace?.dirty && controller) {
        if (workspace.revision !== reviewed.current.workspace)
          throw new Error("资料已更新，请检查当前内容后再次确认。");
        await controller.prepareMaterials(reviewed.current.workspace!);
      }
      await onCommit();
      setAppliedRevision(revisionKey);
      setView(null);
      await controller?.refreshMaterials();
    } catch (e) {
      setError(e instanceof Error && !("response" in e) ? e.message : await errorMessage(e));
    } finally {
      setSaving(false);
      flight.current = false;
    }
  }
  function primaryAction() {
    if (locked) return;
    if (blockedFiles.length) openMaterial("purpose", blockedFiles[0]!.id);
    else if (issueMaterial) openMaterial("issues", issueMaterial.id);
    else if (failedMaterial) openMaterial("purpose", failedMaterial.id);
    else if (unusableMaterial) openMaterial("purpose", unusableMaterial.id);
    else if (unboundMaterial) openMaterial("settings", unboundMaterial.id);
    else if (needsSource) controller?.addMaterials(true);
    else void confirm();
  }
  function inspect() {
    reviewed.current = { workspace: workspace?.revision, draft: draft.revision };
    setError("");
    setView("confirm");
  }
  return (
    <>
      <div className="go-card mf-plan-card" data-testid="goal-plan-card">
        <h3>{editing ? "方案已更新" : "学习方案"}</h3>
        <div className="mf-plan-summary">
          <UIIcon name="bars" width="18" />
          <span>{points.length} 个知识点</span>
        </div>
        {draft.daily_minutes != null && (
          <div className="mf-plan-summary">
            <UIIcon name="clock" width="18" />
            <span>每天 {draft.daily_minutes} 分钟</span>
          </div>
        )}
        <div className="mf-plan-summary">
          <UIIcon name="book" width="18" />
          <span>{selected.length ? range : "围绕学习主题安排"}</span>
        </div>
        {changes.map(([key, names]) => (
          <p className="mf-change-line" key={key}>
            <span>{changeLabels[key]}</span>
            {names.join("、")}
          </p>
        ))}
        {editing && workspace?.dirty && (
          <p className="mf-caption">
            {changed.length ? `${changed.length} 份资料有待应用的修改` : "内容范围有待应用的修改"}
          </p>
        )}
        {readOnly || alreadyApplied ? (
          <p className="mf-caption">{editing ? "修改已应用" : "目标已创建"}</p>
        ) : (
          <MaterialButton disabled={locked || !ready || !hasChanges} onClick={inspect}>
            {loadingMaterials ? (
              <>
                <Spinner size="xs" />
                正在加载方案…
              </>
            ) : editing ? (
              "查看修改"
            ) : (
              "查看并创建"
            )}
          </MaterialButton>
        )}
      </div>
      {view && (
        <BottomSheet
          title={view === "plan" ? "学习内容" : editing ? "确认修改" : "确认创建"}
          onClose={() => setView(null)}
          onBack={() => (view === "plan" ? setView("confirm") : setView(null))}
          presentation="page"
          showClose={false}
          pending={locked}
          inactive={modeOpen || orderOpen}
          className="material-page mf-page mf-confirm-page"
          backdropStyle={viewport}
          footer={
            <div className="material-footer mf-footer">
              {view === "plan" ? (
                <MaterialButton secondary onClick={() => setView(null)}>
                  返回对话调整
                </MaterialButton>
              ) : (
                <>
                  {error && (
                    <p className="mf-local-error" role="alert">
                      {error}
                    </p>
                  )}
                  <MaterialButton
                    disabled={locked || waitingForFiles || preparing || !ready}
                    onClick={primaryAction}
                  >
                    {saving || committing ? (
                      <>
                        <Spinner size="xs" />
                        正在{editing ? "应用" : "创建"}…
                      </>
                    ) : (
                      primaryLabel
                    )}
                  </MaterialButton>
                  {editing && <p className="mf-caption mf-centered">确认前，继续使用当前版本。</p>}
                </>
              )}
            </div>
          }
        >
          <div className="material-body mf-body">
            <h2 className="mf-goal-title">{draft.domain}</h2>
            {view === "plan" ? (
              <GoalPlanDetails draft={draft} busy={locked} />
            ) : (
              <>
                <section className="mf-group">
                  <h3 className="mf-section-heading">
                    <span>{editing ? "学习资料变更" : "学习资料"}</span>
                    {controller && (
                      <PressButton
                        className="mf-header-action"
                        disabled={locked}
                        onClick={() => controller.addMaterials(true)}
                      >
                        <UIIcon name="plus" width="16" />
                        添加
                      </PressButton>
                    )}
                  </h3>
                  {selected.length ? (
                    selected.map((material) => (
                      <PressButton
                        className="mf-confirm-source"
                        key={material.id}
                        onClick={() => openMaterial("purpose", material.id)}
                        disabled={locked}
                      >
                        <SourceIcon type={material.file_type} />
                        <span>
                          <strong>{material.title}</strong>
                          <small>
                            {material.issue_count
                              ? `${material.issue_count} 处待处理`
                              : material.status === "review"
                                ? `${material.role === "primary" ? "主要依据" : "补充参考"} · 已读取`
                                : material.status === "failed" || material.status === "cancelled"
                                  ? "处理未完成"
                                  : "正在整理学习内容"}
                          </small>
                        </span>
                        <UIIcon name="next" width="16" />
                      </PressButton>
                    ))
                  ) : !pendingFiles.length ? (
                    <p className="mf-caption">
                      {waitingForFiles ? "正在读取上传资料" : "围绕学习主题安排，可添加参考资料"}
                    </p>
                  ) : null}
                  {pendingFiles.map((file) => (
                    <PressButton
                      className="mf-confirm-source mf-source-pending"
                      key={file.id}
                      disabled={locked}
                      onClick={() => openMaterial("purpose", file.id)}
                    >
                      <SourceIcon type={file.file_type} />
                      <span>
                        <strong>{file.filename}</strong>
                        <small>
                          {file.status === "failed"
                            ? "读取失败，查看并重试"
                            : file.truncated
                              ? "文件内容读取不完整"
                              : file.status === "ready"
                                ? "正在加入学习资料"
                                : "正在读取"}
                        </small>
                      </span>
                      {file.status === "parsing" || file.status === "digesting" ? (
                        <Spinner size="xs" />
                      ) : (
                        <UIIcon name="next" width="16" />
                      )}
                    </PressButton>
                  ))}
                  {editing &&
                    changed
                      .filter((material) => !material.selected)
                      .map((material) => (
                        <p className="mf-change-line" key={material.id}>
                          <span>停止使用</span>
                          {material.title}
                        </p>
                      ))}
                </section>
                <section className="mf-group">
                  <h3 className="mf-section-heading">
                    <span>{editing ? "知识点变更" : "学习内容"}</span>
                    {editing && (
                      <PressButton className="mf-header-action" onClick={() => setView("plan")}>
                        完整内容
                      </PressButton>
                    )}
                  </h3>
                  {editing ? (
                    changes.length ? (
                      changes.map(([key, names]) =>
                        names.map((name) => (
                          <p className="mf-change-line" key={`${key}:${name}`}>
                            <span>{changeLabels[key]}</span>
                            {name}
                          </p>
                        )),
                      )
                    ) : (
                      <p className="mf-caption">知识点未变更</p>
                    )
                  ) : (
                    <PressButton className="mf-setting-row" onClick={() => setView("plan")}>
                      <UIIcon name="bars" width="20" />
                      <span>
                        <strong>
                          {(draft.chapters ?? []).length} 章 · {points.length} 个知识点
                        </strong>
                        <small>
                          {proposalCount ? `${proposalCount} 条可选补充建议` : "查看章节与知识点"}
                        </small>
                      </span>
                      <UIIcon name="next" width="16" />
                    </PressButton>
                  )}
                </section>
                <section className="mf-group mf-schedule-group">
                  <h3>学习设置</h3>
                  {editing ? (
                    <>
                      {showMaterialRange && (
                        <PressButton
                          className="mf-setting-row"
                          disabled={locked || !controller}
                          onClick={() => {
                            setError("");
                            setModeOpen(true);
                          }}
                        >
                          <UIIcon name="book" width="20" />
                          <span>内容范围</span>
                          <small>{range}</small>
                          <UIIcon name="next" width="16" />
                        </PressButton>
                      )}
                      <p>用于之后新生成的题目、知识卡和课程。</p>
                      <p className="mf-caption">已有学习记录保留。</p>
                      {editSummary?.cancelled_reservations.length ? (
                        <p className="mf-local-error">
                          同时取消 {editSummary.cancelled_reservations.length} 条尚未生成的预约。
                        </p>
                      ) : null}
                    </>
                  ) : (
                    <>
                      <div className="mf-setting-row">
                        <UIIcon name="clock" width="20" />
                        <span>每天学习</span>
                        <small>{draft.daily_minutes} 分钟</small>
                        <span className="mf-setting-spacer" aria-hidden="true" />
                      </div>
                      {showMaterialRange && (
                        <PressButton
                          className="mf-setting-row"
                          disabled={locked || !controller}
                          onClick={() => {
                            setError("");
                            setModeOpen(true);
                          }}
                        >
                          <UIIcon name="book" width="20" />
                          <span>内容范围</span>
                          <small>{range}</small>
                          <UIIcon name="next" width="16" />
                        </PressButton>
                      )}
                      {onSaveLearningMode && !readOnly && (
                        <PressButton
                          className="mf-setting-row"
                          disabled={locked}
                          onClick={() => {
                            setOrderError("");
                            setOrderOpen(true);
                          }}
                        >
                          <UIIcon
                            name={learningMode === "knowledge_first" ? "book" : "file"}
                            width="20"
                          />
                          <span>学习顺序</span>
                          <small>{learningModeLabel}</small>
                          <UIIcon name="next" width="16" />
                        </PressButton>
                      )}
                      <div className="mf-setting-row">
                        <UIIcon name="file" width="20" />
                        <span>首次题量</span>
                        <small>{draft.initial_question_count} 题</small>
                        <span className="mf-setting-spacer" aria-hidden="true" />
                      </div>
                    </>
                  )}
                </section>
                {!editing && selected.length > 0 && (
                  <p className="mf-caption">资料用于后续出题、知识卡和课程。</p>
                )}
              </>
            )}
          </div>
        </BottomSheet>
      )}
      {orderOpen && !editing && !readOnly && onSaveLearningMode && (
        <BottomSheet title="学习顺序" onClose={() => setOrderOpen(false)} pending={locked}>
          <div className="mf-picker">
            {LEARNING_MODES.map((mode) => (
              <PressButton
                key={mode.value}
                className="mf-setting-row"
                disabled={locked}
                aria-pressed={learningMode === mode.value}
                onClick={() => void saveOrder(mode.value)}
              >
                <span>
                  <strong>{mode.label}</strong>
                  <small>{mode.description}</small>
                </span>
                {learningMode === mode.value && <UIIcon name="check" width="18" />}
              </PressButton>
            ))}
            <div className="mf-order-status">
              {orderSaving && (
                <p className="mf-caption" role="status">
                  <Spinner size="xs" /> 正在保存…
                </p>
              )}
              {orderError && (
                <p className="mf-local-error" role="alert">
                  {orderError}
                </p>
              )}
            </div>
          </div>
        </BottomSheet>
      )}
      {modeOpen && controller && (
        <BottomSheet title="内容范围" onClose={() => setModeOpen(false)} pending={locked}>
          <div className="mf-picker">
            {(["topic", "materials"] as const).map((mode) => (
              <PressButton
                className="mf-setting-row"
                key={mode}
                disabled={locked || (mode === "materials" && !selected.length)}
                aria-pressed={workspace?.mode === mode}
                onClick={() => {
                  setError("");
                  void controller
                    .setMaterialMode(mode)
                    .then(() => setModeOpen(false))
                    .catch(async (e) => setError(await errorMessage(e)));
                }}
              >
                <span>
                  {mode === "materials"
                    ? "仅限资料"
                    : selected.length
                      ? "以资料为主，可补充解释"
                      : "围绕主题学习"}
                </span>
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
    </>
  );
};
export default ConfirmCard;
