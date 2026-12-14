import { useState } from "react";
import BottomSheet from "@/components/ui/BottomSheet";
import StateView from "@/components/ui/StateView";
import UIIcon from "@/components/ui/UIIcon";
import type { OutlineSummary } from "@/types/outline";

export default function LessonTargetPicker({
  targets,
  selectedId,
  onSelect,
  onClose,
}: {
  targets: OutlineSummary[];
  selectedId: string;
  onSelect: (id: string) => void;
  onClose: () => void;
}) {
  const [search, setSearch] = useState("");
  const items = targets.filter((target) =>
    target.domain.toLowerCase().includes(search.trim().toLowerCase()),
  );
  return (
    <BottomSheet title="选择学习目标" onClose={onClose} className="sound-sheet sound-target-picker">
      {targets.length > 6 && (
        <input
          className="sound-search"
          aria-label="搜索学习目标"
          placeholder="搜索学习目标"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      )}
      {items.length ? (
        <div className="sound-choice-list">
          {items.map((target) => (
            <button
              type="button"
              key={target.id}
              className="sound-choice"
              aria-pressed={target.id === selectedId}
              onClick={() => onSelect(target.id)}
            >
              <span>
                <strong>{target.domain}</strong>
                <small>{target.kp_stats.total} 个知识点</small>
              </span>
              <span className="sound-checkbox">
                {target.id === selectedId && <UIIcon name="check" width="15" height="15" />}
              </span>
            </button>
          ))}
        </div>
      ) : (
        <StateView title="没有匹配的学习目标" message="换个关键词试试" />
      )}
    </BottomSheet>
  );
}
