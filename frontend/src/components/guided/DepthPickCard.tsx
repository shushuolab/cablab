/**
 * 深度档位选择卡(3-6 档, AI 按主题自由生成) — 复用自由输入的 DepthOptionCard(零改动),
 * 外层 wrapper 加"AI 推荐"角标(选定后保留, 提示用户所选即推荐档)。
 *
 * 交互: 点选先弹确认框(卡片列表较长, 滚动中易误触); 确认后请求期间
 * 该档位呈预选中态并显示提交提示, AI 回应由时间线的思考气泡承接。
 */

import { useState } from "react";
import type { FC } from "react";

import AlertDialog from "@/components/AlertDialog";
import DepthOptionCard from "@/components/outline/DepthOptionCard";
import type { DepthOption } from "@/types/outline";
import type { GuidedDraft } from "@/types/guidedOutline";

interface Props {
  draft: GuidedDraft;
  onPick: (depthType: string) => Promise<void>;
  busy: boolean;
}

const DepthPickCard: FC<Props> = ({ draft, onPick, busy }) => {
  const options = draft.depth_options ?? [];
  const chosen = draft.depth_type;
  const [confirmOpt, setConfirmOpt] = useState<DepthOption | null>(null);
  const [pendingPick, setPendingPick] = useState<string | null>(null);

  if (options.length === 0) return null;

  const runPick = async (depthType: string) => {
    setPendingPick(depthType);
    try {
      await onPick(depthType);
    } finally {
      setPendingPick(null);
    }
  };

  return (
    <div className="go-card go-depth-pick">
      <div className="go-card-caption">选择学习深度</div>
      {options.map((opt) => (
        <div key={opt.depth_type} className="go-depth-option-wrap">
          {draft.recommended_depth === opt.depth_type && (
            <span className="go-badge-recommend">推荐</span>
          )}
          <DepthOptionCard
            disabled={busy || chosen !== null || pendingPick !== null}
            option={opt}
            selected={chosen === opt.depth_type || pendingPick === opt.depth_type}
            onSelect={() => {
              if (chosen === null && !busy && pendingPick === null) setConfirmOpt(opt);
            }}
          />
        </div>
      ))}
      {pendingPick !== null && <div className="go-card-done-hint">正在提交选择…</div>}
      {chosen !== null && (
        <div className="go-card-done-hint">已选择。需要更换深度，可在对话中说明。</div>
      )}

      <AlertDialog
        open={confirmOpt !== null}
        title={`选择「${confirmOpt?.label ?? ""}」？`}
        confirmText="确认选择"
        cancelText="再想想"
        variant="primary"
        onConfirm={() => {
          const opt = confirmOpt;
          setConfirmOpt(null);
          if (opt) void runPick(opt.depth_type);
        }}
        onCancel={() => setConfirmOpt(null)}
      />
    </div>
  );
};

export default DepthPickCard;
