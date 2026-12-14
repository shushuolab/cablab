import Spinner from "@/components/Spinner";
import type { Chapter, ChapterGenerationStatusItem, KnowledgePoint } from "@/types/outline";

interface Props {
  chapters: Chapter[];
  knowledgePoints: KnowledgePoint[];
  chapterGenerationStatus?: ChapterGenerationStatusItem[];
}

function getChapterStatus(
  chapterIndex: number,
  statusList: ChapterGenerationStatusItem[] | undefined,
): ChapterGenerationStatusItem["status"] | null {
  return statusList?.find((s) => s.chapter_index === chapterIndex)?.status ?? null;
}

export default function ChapterTree({ chapters, knowledgePoints, chapterGenerationStatus }: Props) {
  const kpMap = new Map(knowledgePoints.map((kp) => [kp.id, kp]));

  return (
    <div className="chapter-tree">
      {chapters.map((ch, chIdx) => {
        const chapterKps = ch.children
          .map((kpId) => kpMap.get(kpId))
          .filter((kp): kp is KnowledgePoint => kp != null)
          .sort((a, b) => a.order_index - b.order_index);
        const status = getChapterStatus(chIdx, chapterGenerationStatus);
        const isReady = chapterKps.length > 0 || status === "completed";

        return (
          <div key={chIdx} className="chapter-section">
            <div className="chapter-header">
              <span className="chapter-index">第{chIdx + 1}章</span>
              <span className="chapter-title">{ch.title}</span>
            </div>
            {ch.description && <p className="chapter-desc">{ch.description}</p>}
            {isReady ? (
              chapterKps.length > 0 ? (
                <ul className="kp-list">
                  {chapterKps.map((kp) => (
                    <li key={kp.id} className="kp-item">
                      <span className={`kp-mastery ${kp.mastery_tag}`} />
                      <span className="kp-title">{kp.title}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="chapter-loading">该章节未生成知识点</p>
              )
            ) : status === "failed" ? (
              <div className="chapter-loading">
                <span className="chapter-loading-error">生成失败，请返回重试</span>
              </div>
            ) : (
              <div className="chapter-loading">
                <Spinner size="sm" />
                <span>AI 正在生成知识点...</span>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
