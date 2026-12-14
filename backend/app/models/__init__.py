"""
SQLAlchemy ORM 模型模块。

每个模型映射到一张数据库表。在此导入所有模型，以便 Alembic 自动生成迁移脚本时能够发现它们。
"""

from app.models.background_job import BackgroundJob
from app.models.chat_attachment import AttachmentBatch
from app.models.debate import DebateMessage, DebateSession, DebateSummary
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.file_security import FileSecurityEvent
from app.models.generation import GenerationOperation
from app.models.guided_outline import GuidedDraftFile, GuidedOutlineDraft, GuidedOutlineMessage
from app.models.knowledge_card import CardChatConversation, CardChatMessage, KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.learning import KpAssessmentSpec, KpLearningEvent, KpMemoryState, QuestionAttempt
from app.models.learning_material import (
    LearningMaterial,
    MaterialEditTurn,
    MaterialEmbedding,
    MaterialEvidenceIssue,
    MaterialVersion,
    MaterialWorkspace,
)
from app.models.lesson_chat import LessonChatConversation, LessonChatMessage, LessonChatSummary
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonSchedule, LessonScheduleRun
from app.models.outline import Outline
from app.models.outline_edit import OutlineEdit
from app.models.plan import Plan
from app.models.question import Question
from app.models.refresh_token import RefreshToken
from app.models.resource import ResourceCollection, ResourceItem, ResourceSearch, ResourceSiteIcon
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.models.user_profile import UserProfile, UserProfileMaterial, UserProfileRevision
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.models.zhihu import ZhihuAPIConfig
