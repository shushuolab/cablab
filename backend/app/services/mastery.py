"""掌握状态入口。评估只消费结构化学习事实, 不再累计虚构分数。"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_point import KnowledgePoint
from app.models.question import Question
from app.models.response import Response
from app.services.learning import process_answer


async def update_mastery_after_answer(
    db: AsyncSession,
    response: Response,
    kp: KnowledgePoint,
    user_id: UUID,
) -> None:
    question = await db.get(Question, response.question_id)
    if question is not None:
        await process_answer(db, response, question, user_id)
