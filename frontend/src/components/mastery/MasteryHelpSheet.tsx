import BottomSheet from "@/components/ui/BottomSheet";
import UIIcon from "@/components/ui/UIIcon";

const entries = [
  [
    "每个目标的掌握度",
    "只计算这个目标已练知识点的平均掌握度，未开始的知识点不计入。已练数量单独展示，掌握度不代表整个目标的学习进度。",
  ],
  [
    "掌握度为 0%",
    "尚无有效测验结果时显示带感叹号的 0%；测验答错且尚无验证成功的内容时，可能显示 0%。学过不等于已经通过验证。",
  ],
  [
    "预计提升",
    "每个目标独立预测：本目标今日任务未完成时，按剩余任务预测；完成后，按本目标的补充练习顺序预测。假设题目全部独立答对，显示预计达到的掌握度，并非增加的百分比。答题前不要翻看知识卡；预测会随时间、练习内容和学习记录更新。",
  ],
  [
    "跨日验证",
    "学习后的下一自然日，不看提示独立答对，即可验证相应内容。同一天反复答题、翻卡和听课仍有学习价值，但不替代跨日验证。",
  ],
  [
    "补充练习",
    "完成本目标今日任务后，可针对该目标或知识点补充练习，不受其他目标进度影响。目标练习只安排已练、到期或待验证的知识点，每轮有固定题量，不占每日学习目标。未完成时可以继续原来的复习。",
  ],
  [
    "记忆变化与保持率",
    "掌握度随时间变化，按时复习可以巩固记忆。保持率是全部目标跨日独立重测的正确率，每个知识点每天计一次。",
  ],
];

export default function MasteryHelpSheet({ onClose }: { onClose: () => void }) {
  return (
    <BottomSheet title="掌握度说明" onClose={onClose}>
      <div className="ms-help-list">
        {entries.map(([title, desc]) => (
          <section className="ms-help-item" key={title}>
            <span className="ms-help-item-vis">
              <UIIcon name="book" />
            </span>
            <div className="ms-help-item-text">
              <h3 className="ms-help-item-title">{title}</h3>
              <p className="ms-help-item-desc">{desc}</p>
            </div>
          </section>
        ))}
      </div>
    </BottomSheet>
  );
}
