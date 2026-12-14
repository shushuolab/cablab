import { useMemo, useState } from "react";
import PressButton from "@/components/ui/PressButton";
import BottomSheet from "@/components/ui/BottomSheet";
import StateView from "@/components/ui/StateView";
import UIIcon from "@/components/ui/UIIcon";
import LessonTargetPicker from "@/components/lesson/LessonTargetPicker";
import type { useLessonTargets } from "@/hooks/useLessonTargets";
import type { ReadyLesson } from "@/services/easyLesson";
import type { KnowledgePoint, Outline } from "@/types/outline";

interface Props {
  pending?: boolean;
  target: ReturnType<typeof useLessonTargets>;
  readyLessons: ReadyLesson[];
  preparingKpIds: string[];
  mode?: "realtime" | "reserve";
  initialSelected?: string[];
  onSelect: (kps: KnowledgePoint[], outline: Outline) => void;
  onClose: () => void;
}
const masteryLabels = { mastered: "保持稳定", partial: "学习中", unknown: "未学习" };

/** Full-page selection with short target selection layered above it. */
export default function LessonKpPicker({
  pending = false,
  target,
  readyLessons,
  preparingKpIds,
  mode = "realtime",
  initialSelected = [],
  onSelect,
  onClose,
}: Props) {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState(initialSelected);
  const [choosingTarget, setChoosingTarget] = useState(false);
  const [hint, setHint] = useState("");
  const { outline, loading, error } = target;
  const points = useMemo(
    () =>
      outline?.knowledge_points.filter((kp) =>
        kp.title.toLowerCase().includes(search.trim().toLowerCase()),
      ) ?? [],
    [outline, search],
  );
  const chosen = selected
    .map((id) => outline?.knowledge_points.find((kp) => kp.id === id))
    .filter((kp): kp is KnowledgePoint => kp !== undefined);
  const toggle = (id: string) => {
    setSelected((previous) => {
      if (previous.includes(id)) return previous.filter((value) => value !== id);
      if (previous.length >= 10) return previous;
      return [...previous, id];
    });
    setHint(!selected.includes(id) && selected.length >= 10 ? "一堂课最多选择 10 个知识点" : "");
  };
  return (
    <>
      <BottomSheet
        title="课堂内容"
        presentation="page"
        pending={pending}
        onClose={onClose}
        className="sound-sheet sound-kp-picker"
        footer={
          <>
            <p className="sound-footer-note" aria-live="polite">
              {hint || `已选 ${chosen.length} 个知识点`}
            </p>
            <PressButton
              type="button"
              className="sound-primary"
              disabled={pending || loading || error || !chosen.length}
              onClick={() => {
                if (outline) onSelect(chosen, outline);
              }}
            >
              {pending ? "正在启动…" : mode === "reserve" ? "确认课堂内容" : "下一步"}
            </PressButton>
          </>
        }
      >
        <div className="sound-eyebrow">
          {mode === "reserve" ? "预约 / 选择内容" : "新建 / 选择内容"}
        </div>
        <h2 className="sound-title">选择知识点</h2>
        <p className="sound-description">同一目标下，最多合并 10 个知识点。</p>
        <input
          type="search"
          className="sound-search"
          aria-label="搜索知识点"
          placeholder="搜索知识点"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <PressButton
          type="button"
          className="sound-target"
          onClick={() => setChoosingTarget(true)}
          disabled={pending || !target.targets.length}
        >
          <span>
            <small>学习目标</small>
            <strong>
              {outline?.domain ??
                target.targets.find((item) => item.id === target.selectedId)?.domain ??
                "选择学习目标"}
            </strong>
          </span>
          <UIIcon name="next" width="16" height="16" />
        </PressButton>
        {loading ? (
          <StateView title="正在加载知识点" />
        ) : error ? (
          <StateView
            error
            title="知识点加载失败"
            message="请检查网络后重试"
            action={
              <PressButton type="button" className="sound-secondary" onClick={target.retry}>
                重新加载
              </PressButton>
            }
          />
        ) : !points.length ? (
          <StateView
            title={search ? "没有匹配的知识点" : "还没有可用知识点"}
            message={search ? "换个关键词试试" : "知识点准备完成后，即可创建课堂"}
            action={
              !search ? (
                <PressButton type="button" className="sound-secondary" onClick={target.retry}>
                  刷新知识点
                </PressButton>
              ) : undefined
            }
          />
        ) : (
          <>
            <div className="sound-section-label">
              可选内容<span>{chosen.length}/10</span>
            </div>
            <div className="sound-choice-list">
              {points.map((kp) => {
                const ready = readyLessons.find((lesson) =>
                  (lesson.kp_ids ?? [lesson.kp_id]).includes(kp.id),
                );
                const preparing = preparingKpIds.includes(kp.id);
                const checked = selected.includes(kp.id);
                return (
                  <PressButton
                    key={kp.id}
                    type="button"
                    className="sound-choice"
                    aria-pressed={checked}
                    disabled={pending}
                    onClick={() => toggle(kp.id)}
                  >
                    <span className="sound-checkbox">
                      {checked && <UIIcon name="check" width="15" height="15" />}
                    </span>
                    <span>
                      <strong>{kp.title}</strong>
                      <small>
                        {preparing
                          ? "有课堂准备中"
                          : ready
                            ? "已有课堂可回放"
                            : masteryLabels[kp.mastery_tag]}
                      </small>
                    </span>
                  </PressButton>
                );
              })}
            </div>
          </>
        )}
      </BottomSheet>
      {choosingTarget && (
        <LessonTargetPicker
          targets={target.targets}
          selectedId={target.selectedId}
          onClose={() => setChoosingTarget(false)}
          onSelect={(id) => {
            if (id !== target.selectedId) {
              setSelected([]);
              setSearch("");
              setHint("");
              target.select(id);
            }
            setChoosingTarget(false);
          }}
        />
      )}
    </>
  );
}
