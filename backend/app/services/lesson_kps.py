"""轻松一课多知识点集合校验。

一节课最多合并 settings.lesson_max_kps 个知识点, 且必须属于同一个大纲
(上下文合并只支持同目标)。本模块是实时管线 (easy_lesson_service) 与
预定管线 (lesson_reservation_service) 的中立依赖 — 错误类型在函数内
延迟导入，避免服务间循环依赖。

ANY-OVERLAP 去重语义: 一个知识点每天最多出现在一节课/一个有效预定中,
find_overlap() 对既有行 (EasyLesson / LessonReservation) 的
effective_kp_ids 与目标集合求交。
"""

import logging
from collections.abc import Iterable, Sequence
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline

logger = logging.getLogger(__name__)


async def validate_kp_set(
    db: AsyncSession, user_id: UUID, kp_ids: Sequence[UUID], outline_id: UUID
) -> list[KnowledgePoint]:
    """校验并归一多知识点选择, 返回按输入顺序去重后的知识点行。

    规则 (上限的权威校验位置, 实时与预定两条管线共用):
    - 数量 1..settings.lesson_max_kps;
    - 大纲必须属于该用户;
    - 每个知识点必须存在且归属 outline_id (一节课只允许同一目标下的知识点)。
    """
    from app.services.lesson_reservation_service import LessonReservationInvalidError

    # 保序去重
    seen: set[UUID] = set()
    unique_ids: list[UUID] = []
    for kp_id in kp_ids:
        if kp_id not in seen:
            seen.add(kp_id)
            unique_ids.append(kp_id)

    if not unique_ids:
        raise LessonReservationInvalidError("LESSON_KP_REQUIRED", "请选择至少 1 个知识点")
    max_kps = get_settings().lesson_max_kps
    if len(unique_ids) > max_kps:
        raise LessonReservationInvalidError("LESSON_TOO_MANY_KPS", f"一节课最多选择 {max_kps} 个知识点")

    # 目标归属 (知识点经目标间接归属用户)
    outline_ok = await db.execute(select(Outline.id).where(Outline.id == outline_id, Outline.user_id == user_id))
    if outline_ok.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="目标不存在")

    result = await db.execute(
        select(KnowledgePoint).where(
            KnowledgePoint.id.in_(unique_ids),
            KnowledgePoint.outline_id == outline_id,
            KnowledgePoint.removed_at.is_(None),
        )
    )
    rows = {kp.id: kp for kp in result.scalars().all()}
    if len(rows) != len(unique_ids):
        # 有知识点不存在或不属于该大纲
        raise HTTPException(status_code=404, detail="知识点不存在")

    return [rows[kp_id] for kp_id in unique_ids]


def find_overlap(rows: Iterable[EasyLesson | LessonReservation], target_ids: set[UUID]) -> UUID | None:
    """ANY-OVERLAP 检查: 任一行的 effective_kp_ids 与目标集合有交集即命中。

    返回首个重叠的知识点 ID (无重叠返回 None); 调用方通常已持有知识点标题,
    可自行渲染提示文案。
    """
    for row in rows:
        for kp_id in row.effective_kp_ids:
            if kp_id in target_ids:
                return kp_id
    return None
