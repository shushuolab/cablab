"""知识图谱服务 — 构建带统计的树形结构。

按大纲章节组织知识点，并为每个知识点附加答题统计数据。
"""

from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response


async def build_knowledge_graph(db: AsyncSession, outline_id: UUID, user_id: UUID) -> dict:
    """构建指定大纲的知识图谱。

    返回结构：
    - outline_id, domain, depth_type, status
    - chapters: 章节列表，每章包含 children（知识点节点列表）
    - kp_stats: 知识点统计（total / mastered / partial / unknown）

    每个知识点节点包含：id, title, description, mastery_tag, chapter_index,
    order_index, stats（total_answered, correct_rate, latest_mastery, last_answered）
    """
    outline = (await db.execute(select(Outline).where(Outline.id == outline_id))).scalar_one_or_none()
    if not outline:
        return None
    if outline.user_id != user_id:
        return None

    # 获取大纲下所有知识点，按章节和排序索引排列
    kps_result = await db.execute(
        select(KnowledgePoint)
        .where(KnowledgePoint.outline_id == outline_id, KnowledgePoint.removed_at.is_(None))
        .order_by(KnowledgePoint.chapter_index, KnowledgePoint.order_index)
    )
    knowledge_points = list(kps_result.scalars().all())

    kp_ids = [kp.id for kp in knowledge_points]
    kp_stats_map: dict[UUID, dict] = {}

    if kp_ids:
        # 聚合每个知识点的答题统计
        stats_result = await db.execute(
            select(
                Question.kp_id,
                func.count(Response.id).label("total"),
                func.sum(
                    case(
                        (Response.final_verdict == "ai_correct", 1),
                        else_=0,
                    )
                ).label("correct"),
                func.max(Response.answered_at).label("last_answered"),
            )
            .join(Response, Response.question_id == Question.id)
            .where(Question.kp_id.in_(kp_ids))
            .group_by(Question.kp_id)
        )
        for row in stats_result.all():
            total = row.total or 0
            kp_stats_map[row.kp_id] = {
                "total_answered": total,
                "correct_rate": round((row.correct or 0) / total, 2) if total > 0 else 0.0,
                "latest_mastery": None,
                "last_answered": row.last_answered,
            }

    # 按章节构建树形结构
    chapters_json = outline.chapters_json or []
    chapter_map = {
        i: {"index": i, "title": ch.get("title", ""), "description": ch.get("description", ""), "children": []}
        for i, ch in enumerate(chapters_json)
    }

    mastered = partial = unknown = 0
    for kp in knowledge_points:
        if kp.mastery_tag == "mastered":
            mastered += 1
        elif kp.mastery_tag == "partial":
            partial += 1
        else:
            unknown += 1

        node = {
            "id": kp.id,
            "title": kp.title,
            "description": kp.description,
            "mastery_tag": kp.mastery_tag,
            "chapter_index": kp.chapter_index,
            "order_index": kp.order_index,
            "stats": kp_stats_map.get(kp.id),
        }

        ch_idx = kp.chapter_index
        if ch_idx not in chapter_map:
            chapter_map[ch_idx] = {
                "index": ch_idx,
                "title": f"第 {ch_idx + 1} 章",
                "description": "",
                "children": [],
            }
        chapter_map[ch_idx]["children"].append(node)

    chapters = [chapter_map[i] for i in sorted(chapter_map.keys())]

    return {
        "outline_id": outline.id,
        "domain": outline.domain,
        "depth_type": outline.depth_type,
        "status": outline.status,
        "chapters": chapters,
        "kp_stats": {
            "total": len(knowledge_points),
            "mastered": mastered,
            "partial": partial,
            "unknown": unknown,
        },
    }
