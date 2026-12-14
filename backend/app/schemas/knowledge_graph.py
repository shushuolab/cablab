"""Knowledge Graph 模块的 Pydantic 响应模型。

用于返回知识结构图谱的层级关系与统计数据。
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.schemas.outline import KnowledgePointStats, MasteryTag


class KPNodeStats(BaseModel):
    """知识图谱中单个知识点的答题统计信息。"""

    total_answered: int = 0
    correct_rate: float = 0.0
    latest_mastery: float | None = None
    last_answered: datetime | None = None


class KPGraphNode(BaseModel):
    """知识图谱中的知识点节点。"""

    id: UUID
    title: str
    description: str
    mastery_tag: MasteryTag
    chapter_index: int
    order_index: int
    stats: KPNodeStats | None = None


class ChapterGroup(BaseModel):
    """知识图谱中的章节分组，包含下属知识点节点。"""

    index: int
    title: str
    description: str
    children: list[KPGraphNode] = []


class KnowledgeGraphResponse(BaseModel):
    """知识图谱接口的响应体，包含大纲基本信息与章节分组。"""

    outline_id: UUID
    domain: str
    depth_type: str
    status: str
    chapters: list[ChapterGroup] = []
    kp_stats: KnowledgePointStats
