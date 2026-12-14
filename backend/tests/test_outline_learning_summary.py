"""当前小结读取：归属隔离、保留旧正文及空状态。"""

from uuid import uuid4

import pytest
from app.api.v1.outlines import _get_owned_outline
from app.core.database import async_session_factory, engine
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.user import User
from app.services.outline_service import get_learning_summaries
from fastapi import HTTPException


@pytest.mark.asyncio
async def test_current_summary_states_and_owner_isolation():
    try:
        async with async_session_factory() as db:
            user = User(
                password_hash="disabled-test-account",
                id=uuid4(),
                username=f"summary_{uuid4().hex[:12]}",
                nickname="小结测试",
            )
            other = User(
                password_hash="disabled-test-account",
                id=uuid4(),
                username=f"summary_{uuid4().hex[:12]}",
                nickname="其他用户",
            )
            db.add_all([user, other])
            await db.flush()
            outline = Outline(id=uuid4(), user_id=user.id, domain="小结测试", chapters_json=[{"title": "基础"}])
            db.add(outline)
            await db.flush()
            kps = [
                KnowledgePoint(
                    id=uuid4(),
                    outline_id=outline.id,
                    title=f"知识点{i}",
                    description="测试",
                    chapter_index=0,
                    order_index=i,
                )
                for i in range(4)
            ]
            db.add_all(kps)
            await db.flush()
            db.add_all(
                [
                    KpLearningSnapshot(
                        user_id=user.id, kp_id=kps[0].id, summary="掌握趋势: 旧正文", summary_status="generating"
                    ),
                    KpLearningSnapshot(user_id=user.id, kp_id=kps[1].id, summary_status="failed", merge_pending=True),
                    KpLearningSnapshot(user_id=user.id, kp_id=kps[2].id, summary_status="pending", merge_pending=True),
                    KpLearningSnapshot(user_id=other.id, kp_id=kps[3].id, summary="不应泄露", summary_status="ready"),
                ]
            )
            await db.flush()
            result = await get_learning_summaries(db, outline)
            assert [item.status for item in result.items] == ["ready", "failed", "processing", "empty"]
            assert result.items[0].summary == "掌握趋势: 旧正文"
            assert result.items[0].updating
            assert result.items[0].chapter_title == "基础"
            assert not result.items[1].updating
            assert result.items[3].summary is None
            with pytest.raises(HTTPException) as exc:
                await _get_owned_outline(outline.id, other, db)
            assert exc.value.status_code == 403
            await db.rollback()
    finally:
        await engine.dispose()
