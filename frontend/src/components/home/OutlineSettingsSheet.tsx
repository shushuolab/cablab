import "@/styles/content-controls.css";
/**
 * OutlineSettingsSheet — 首页目标卡「配置」bottom sheet。
 *
 * 学习模式 (先练后学 / 知识优先) 切换 + 删除目标 (sheet 之上二次确认弹窗)。
 * sheet 标准配方照 mastery/KpSheet: fixed overlay + stopPropagation + role=dialog
 * + drag handle + body 滚动锁 + backIntercept 栈 (返回先关确认弹窗再关 sheet)。
 * 内层组件以 target.id 为 key 挂载: 状态 (所选模式/确认弹窗) 随目标自然重置,
 * 无需 effect 内同步 setState。
 */

import { useEffect, useRef, useState } from "react";
import type { FC } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import UIIcon from "@/components/ui/UIIcon";

import AlertDialog from "@/components/AlertDialog";
import { deleteOutline, updateOutlineLearningMode } from "@/services/outline";
import { useToastStore } from "@/stores/toast";
import type { LearningMode } from "@/types/outline";
import { onBackPress } from "@/utils/backIntercept";

export interface OutlineSettingsTarget {
  id: string;
  domain: string;
  mode: LearningMode;
}

interface Props {
  target: OutlineSettingsTarget | null;
  onClose: () => void;
  /** 保存/删除成功后触发首页重拉 */
  onChanged: () => void;
}

const MODES: { value: LearningMode; label: string; desc: string }[] = [
  {
    value: "question_first",
    label: "先练后学",
    desc: "优先展示题目卡片",
  },
  {
    value: "knowledge_first",
    label: "先学后练",
    desc: "优先展示知识卡片",
  },
];

const SheetInner: FC<{
  target: OutlineSettingsTarget;
  onClose: () => void;
  onChanged: () => void;
}> = ({ target, onClose, onChanged }) => {
  const [mode, setMode] = useState<LearningMode>(target.mode);
  const [saving, setSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const mutationPending = useRef(false);
  const activeRef = useRef(true);
  const { showToast } = useToastStore();

  useEffect(() => {
    activeRef.current = true;
    return () => {
      activeRef.current = false;
    };
  }, []);

  useEffect(
    () =>
      onBackPress(() => {
        if (mutationPending.current) return true;
        if (confirmDelete) {
          setConfirmDelete(false);
          return true;
        }
        onClose();
        return true;
      }),
    [confirmDelete, onClose],
  );

  const dirty = mode !== target.mode;

  const handleSave = async () => {
    if (mutationPending.current) return;
    mutationPending.current = true;
    setSaving(true);
    try {
      await updateOutlineLearningMode(target.id, mode);
      if (!activeRef.current) return;
      showToast("已保存");
      onChanged();
      onClose();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "保存失败");
    } finally {
      mutationPending.current = false;
      if (activeRef.current) setSaving(false);
    }
  };

  const openDeleteConfirm = () => {
    setConfirmDelete(true);
  };

  const handleDelete = async () => {
    if (mutationPending.current) return;
    mutationPending.current = true;
    setDeleting(true);
    try {
      await deleteOutline(target.id);
      if (!activeRef.current) return;
      showToast("已删除");
      setConfirmDelete(false);
      onClose();
      onChanged();
    } catch (e) {
      if (activeRef.current) showToast(e instanceof Error ? e.message : "删除失败");
    } finally {
      mutationPending.current = false;
      if (activeRef.current) setDeleting(false);
    }
  };

  return (
    <>
      <BottomSheet title={target.domain} onClose={onClose}>
        <div className="os-section-label">学习模式</div>
        <div className="os-modes">
          {MODES.map((m) => (
            <button
              key={m.value}
              type="button"
              className={`os-mode${mode === m.value ? " active" : ""}`}
              aria-pressed={mode === m.value}
              disabled={saving}
              onClick={() => setMode(m.value)}
            >
              <span className="os-option-icon">
                <UIIcon name={m.value === "question_first" ? "file" : "book"} />
              </span>
              <span className="os-option-copy">
                <span className="os-mode-label">{m.label}</span>
                <span className="os-mode-desc">{m.desc}</span>
              </span>
              <span className="os-option-check" aria-hidden="true">
                {mode === m.value && <UIIcon name="check" width="15" height="15" />}
              </span>
            </button>
          ))}
        </div>
        <button type="button" className="os-delete" onClick={openDeleteConfirm}>
          <UIIcon name="trash" width="20" height="20" />
          <span>删除目标</span>
        </button>
        <button
          type="button"
          className="os-save"
          disabled={!dirty || saving}
          onClick={() => void handleSave()}
        >
          {saving ? "保存中…" : "保存"}
        </button>
      </BottomSheet>

      {confirmDelete && (
        <AlertDialog
          open
          className="alert-dialog-above-sheet"
          title="删除知识目标"
          description={
            <>
              <p>{`确定要删除「${target.domain}」吗？学习计划和提醒将一并删除，答题历史、已完成的课堂和辩论记录会保留。此操作不可撤销。`}</p>
            </>
          }
          pending={deleting}
          confirmText={deleting ? "删除中…" : "删除"}
          cancelText="取消"
          onConfirm={() => void handleDelete()}
          onCancel={() => setConfirmDelete(false)}
          variant="danger"
        />
      )}
    </>
  );
};

const OutlineSettingsSheet: FC<Props> = ({ target, onClose, onChanged }) => {
  if (!target) return null;
  // portal 到 body: 挂载点 .home-carousel-section 带 position+z-index 会形成层叠上下文,
  // 不 portal 时 sheet 整体被压在底部 tab-bar (z-index 100) 之下, 底部内容被盖住
  return <SheetInner key={target.id} target={target} onClose={onClose} onChanged={onChanged} />;
};

export default OutlineSettingsSheet;
