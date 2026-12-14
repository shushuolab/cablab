"""所有文字 AI 对话共用的附件处理管线。

存量 guided_files 模块是本模块的兼容导入；保留原文件表、配置键和旧端点，
创建目标、目标编辑、知识卡和题目追问使用相同的校验、提取、分节与 AI 摘要。

设计要点:
- 每个上传文件一行 guided_draft_files, 独立状态机 parsing -> digesting ->
  ready/failed; 上传请求落存储 + 落行后立即派发进程内 asyncio 任务(即时性),
  DB 状态机做兜底 — 服务重启后 recover_stale_files 把无在途任务的处理中行
  标 failed 供用户重试(与 guided 生成的 recover_stale_generation 同一约定)。
- 两层处理: 本地提取(pymupdf/python-docx/openpyxl/纯文本, 无 AI) + AI 消化
  (功能点 file_digest: 短文件单发, 长文件分段压缩后合并)。digest 产物是
  "用户可读 = 实际注入生成 prompt"的同一份 markdown(一份产物、两种渲染)。
- 原始文件对象在 commit 后即清除(original_purged), 提取文本/摘要与 Outline
  同生命周期(draft_id 置空、挂 outline_id); 草稿被清理/账号注销时级联清除。
- 文件行写入不走草稿锁: 单文件单写者(其处理任务), 与 chapters_json 无交集。
- 安全层(v1.1, 全部后端): 上传时 magic byte 与扩展名比对 + zip 炸弹护栏
  (条目数/压缩比) + 宏文档拒绝 + 文本二进制嗅探; 解析期 PDF 页数上限;
  消化期内容合规(compliant=False)。所有安全拒绝写 file_security_events
  审计(独立会话提交, 主事务回滚不丢), 落库行带 sha256 供未来黑名单。
  内容合规现仅 digest 单层(采样覆盖); v1.2 接全量文本审核闸, 风险偏好已定
  fail-closed(显式命中即拒; 审核服务故障时 fail-open + 异步补扫 + 人工下架兜底)。
"""

import asyncio
import contextlib
import hashlib
import io
import logging
import re
import tempfile
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from fastapi import UploadFile
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.core.config import get_settings
from app.models.guided_outline import GuidedDraftFile, GuidedOutlineDraft, PendingStorageDeletion
from app.prompts.guided_file_prompts import (
    FILE_CHUNK_SUMMARY_SYSTEM_PROMPT,
    FILE_DIGEST_MERGE_SYSTEM_PROMPT,
    FILE_DIGEST_SYSTEM_PROMPT,
)
from app.schemas.ai_response import FileChunkSummaryAIResponse, FileDigestAIResponse
from app.services.ai_call import resolve_and_call_ai_json
from app.services.ai_tracing import traced_resource
from app.services.storage import get_storage_backend
from app.services.task_guard import worker_action

logger = logging.getLogger(__name__)

# 支持的文件类型(v1 文本类四种; 图片需 VL 模型, 未开放)
ALLOWED_FILE_TYPES = ("pdf", "docx", "xlsx", "txt")
FILE_TYPE_LABELS = {"pdf": "PDF", "docx": "Word", "xlsx": "Excel", "txt": "TXT"}

# 扩展名 -> 用户可读的转换建议(不支持的近邻格式)
_CONVERT_HINTS = {
    "doc": "暂不支持 .doc 老格式, 请转存为 .docx 后再上传。",
    "xls": "暂不支持 .xls 老格式, 请转存为 .xlsx 后再上传。",
    "ppt": "暂不支持 PPT 文件。",
    "pptx": "暂不支持 PPT 文件。",
}

# 服务重启导致处理中断时的恢复提示(对齐生成恢复文案先例)
RECOVERY_ERROR = "服务重启, 文件理解已中断, 请点击重试。"

# 处理中的状态集合(前端"理解中"与恢复扫描共用)
PROCESSING_STATUSES = ("parsing", "digesting")

_CLEAN_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f]")

# 分段压缩的并发上限(map 阶段)
# 单文件 digest 注入前的展示/注入截断(渲染块另有总预算)
_DIGEST_MAX_CHARS = 2000


class AttachmentOwner(Protocol):
    id: UUID


class GuidedFileError(ValueError):
    """文件上传/处理的用户可读错误(路由映射 400, worker 写 error_message)。"""


class GuidedFileSecurityError(GuidedFileError):
    """安全拒绝(伪装/炸弹/宏/页数超限/内容合规), 写 file_security_events 审计。"""

    def __init__(self, message: str, kind: str = "parse_reject") -> None:
        super().__init__(message)
        self.kind = kind


# ---------------------------------------------------------------------------
# 任务注册表(进程内; 重启后 recover_stale_files 兜底)
# ---------------------------------------------------------------------------

_file_tasks: dict[UUID, set[asyncio.Task]] = {}


def _spawn_file_task(draft_id: UUID, coro: Awaitable) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _file_tasks.setdefault(draft_id, set()).add(task)
    task.add_done_callback(_file_tasks.setdefault(draft_id, set()).discard)
    return task


def has_live_file_tasks(draft_id: UUID) -> bool:
    """该草稿是否有在途文件处理任务(同步读, 单事件循环内安全)。"""
    return bool(_file_tasks.get(draft_id))


async def cancel_file_tasks(draft_id: UUID) -> None:
    """取消并清空某草稿的全部文件处理任务(restart 前调用)。"""
    tasks = _file_tasks.pop(draft_id, set())
    for task in tasks:
        task.cancel()


def dispatch_file_processing(file_id: UUID, draft_id: UUID, user_id: UUID) -> None:
    """上传落库(路由 commit 后)派发提取+消化任务。"""
    _spawn_file_task(draft_id, _process_file_worker(file_id, draft_id, user_id))


# ---------------------------------------------------------------------------
# 校验与上传落库
# ---------------------------------------------------------------------------


def guess_file_type(filename: str) -> str | None:
    suffix = Path(filename or "").suffix.lower().lstrip(".")
    return suffix if suffix in ALLOWED_FILE_TYPES else None


def validate_upload(filename: str, existing_count: int) -> str:
    """校验扩展名与数量上限, 返回文件类型(大小在读完字节后校验)。

    Raises:
        GuidedFileError: 用户可读的中文拒绝原因。
    """
    settings = get_settings()
    suffix = Path(filename or "").suffix.lower().lstrip(".")
    if suffix in _CONVERT_HINTS:
        raise GuidedFileError(_CONVERT_HINTS[suffix])
    if suffix not in ALLOWED_FILE_TYPES:
        allowed = " / ".join(f".{t}" for t in ALLOWED_FILE_TYPES)
        raise GuidedFileError(f"暂不支持该文件格式, 目前支持: {allowed}。")
    if existing_count >= settings.guided_files_max_per_draft:
        raise GuidedFileError(f"本次会话最多上传 {settings.guided_files_max_per_draft} 个文件。")
    return suffix


# ---------------------------------------------------------------------------
# 安全校验(magic byte / zip 炸弹 / 宏 / 二进制嗅探; 纯函数, 单测直测)
# ---------------------------------------------------------------------------

_PDF_MAGIC = b"%PDF"
_ZIP_MAGIC = b"PK\x03\x04"
# zip 炸弹护栏: 条目数上限与解压/压缩比上限(正常 docx/xlsx 比值通常 < 40)
_ZIP_MAX_ENTRIES = 2000
_ZIP_MAX_RATIO = 100
# OOXML 宏载体(宏只存于 docm/xlsm, 但改名混入需显式拒绝)
_MACRO_MARKER = "vbaProject.bin"
# PDF 页数上限(解析期护栏)
_PDF_MAX_PAGES = 5000
_TXT_SNIFF_BYTES = 8192


def validate_magic(data: bytes, file_type: str) -> None:
    """校验文件真实格式与扩展名一致, 拒绝伪装/炸弹/宏/二进制文本。

    Raises:
        GuidedFileSecurityError: kind=upload_reject。
    """
    kind = "upload_reject"
    if file_type == "pdf":
        if not data.startswith(_PDF_MAGIC):
            raise GuidedFileSecurityError("文件内容与扩展名不符(不是有效的 PDF), 已拒收。", kind)
        return
    if file_type in ("docx", "xlsx"):
        if not data.startswith(_ZIP_MAGIC):
            raise GuidedFileSecurityError("文件内容与扩展名不符(不是有效的 Office 文档), 已拒收。", kind)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                names = {i.filename for i in infos}
                total_uncompressed = sum(i.file_size for i in infos)
        except Exception as e:
            raise GuidedFileSecurityError("文件已损坏(zip 容器无法解析), 已拒收。", kind) from e
        if len(infos) > _ZIP_MAX_ENTRIES:
            raise GuidedFileSecurityError(f"文件内含条目过多({len(infos)} 个), 疑似解压攻击, 已拒收。", kind)
        if total_uncompressed > _ZIP_MAX_RATIO * max(1, len(data)):
            raise GuidedFileSecurityError("文件压缩比异常, 疑似解压攻击, 已拒收。", kind)
        if any(name.endswith(_MACRO_MARKER) for name in names):
            raise GuidedFileSecurityError("不支持启用宏的文档, 已拒收。", kind)
        required = "word/document.xml" if file_type == "docx" else "xl/workbook.xml"
        if required not in names:
            raise GuidedFileSecurityError(f"文件内容与扩展名不符(缺少 {required}), 已拒收。", kind)
        return
    # txt: 拒绝明显二进制内容(可执行文件/图片改名混入)
    if b"\x00" in data[:_TXT_SNIFF_BYTES]:
        raise GuidedFileSecurityError("不是有效的文本文件(含二进制内容), 已拒收。", kind)


async def lock_attachment_owner(db: AsyncSession, owner_id: UUID) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"attachments:{owner_id}"}
    )


async def save_uploaded_file(
    db: AsyncSession,
    draft: AttachmentOwner,
    user_id: UUID,
    upload: UploadFile,
    *,
    owner_fields: dict | None = None,
) -> GuidedDraftFile:
    """校验 + 落存储 + 落行(status=parsing); 只 flush, 路由 commit 后再派发任务。

    Raises:
        GuidedFileError: 校验失败(格式/数量/大小/空文件)。
        GuidedFileSecurityError: 安全拒绝(伪装/炸弹/宏/二进制), 已写审计。
    """
    from app.services.generation_jobs import generation_jobs

    settings = get_settings()
    filename = (upload.filename or "").strip() or "未命名文件"
    owner_fields = owner_fields or {"draft_id": draft.id}
    # Serialize count + insert, including callers of the legacy guided endpoints.
    existing = await db.scalar(
        select(func.count())
        .select_from(GuidedDraftFile)
        .filter_by(**owner_fields)
        .where(GuidedDraftFile.deleted_at.is_(None))
    )
    file_type = validate_upload(filename, int(existing or 0))

    data = await upload.read(settings.guided_file_max_bytes + 1)
    if not data:
        raise GuidedFileError("文件内容为空。")
    if len(data) > settings.guided_file_max_bytes:
        limit_mb = settings.guided_file_max_bytes // (1024 * 1024)
        raise GuidedFileError(f"文件超过 {limit_mb}MB 上限。")

    sha256 = hashlib.sha256(data).hexdigest()
    try:
        validate_magic(data, file_type)
    except GuidedFileSecurityError as e:
        # 审计独立会话提交: 路由随后会回滚本事务, 拒绝留痕不能跟着丢
        await record_security_event(user_id, filename, sha256, e.kind, str(e))
        raise

    file_id = uuid4()
    key = f"{draft.id}/{file_id}.{file_type}"
    backend = get_storage_backend(settings.guided_file_oss_prefix)
    await backend.upload(key, data)

    try:
        # 上传原件后写入附件及生成记录，提交成功再派发。
        await generation_jobs.lock(db, user_id)
        await lock_attachment_owner(db, draft.id)
        count = await db.scalar(
            select(func.count())
            .select_from(GuidedDraftFile)
            .filter_by(**owner_fields)
            .where(GuidedDraftFile.deleted_at.is_(None))
        )
        validate_upload(filename, int(count or 0))
        await generation_jobs.reserve_attempt(
            db, user_id, "attachment", f"attachment:{file_id}", context={"file_id": str(file_id)}
        )

        row = GuidedDraftFile(
            id=file_id,
            **owner_fields,
            user_id=user_id,
            filename=filename[:255],
            file_type=file_type,
            size_bytes=len(data),
            storage_key=key,
            status="parsing",
            attempts=1,
            sha256=sha256,
        )
        db.add(row)
        await db.flush()
        logger.info(
            "引导素材已上传: draft=%s, file=%s, name=%s, type=%s, size=%d",
            draft.id,
            file_id,
            filename,
            file_type,
            len(data),
        )
        return row

    except BaseException:
        # 预留或落行失败后不留下无归属原件；存储 I/O 前先释放数据库事务。
        async def cleanup():
            await db.rollback()
            try:
                await backend.delete(key)
            except Exception:
                await queue_original_deletion(db, key)
                await db.commit()
                logger.warning("未入库原件已安排重试清理: file=%s", file_id)

        task = asyncio.create_task(cleanup())
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()
        raise


# ---------------------------------------------------------------------------
# 文本提取(本地, 无 AI; 全部在线程池执行)
# ---------------------------------------------------------------------------


def _clean_text(text: str) -> str:
    text = _CLEAN_RE.sub("", text)
    lines = text.splitlines()
    return "\n".join(line.rstrip() for line in lines if line.strip())


def _decode_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_text(path: Path, file_type: str, max_chars: int) -> tuple[str, bool]:
    """按类型提取正文, 返回 (text, truncated)。解析失败抛 GuidedFileError(用户可读)。"""
    try:
        if file_type == "pdf":
            return _extract_pdf(path, max_chars)
        if file_type == "docx":
            return _extract_docx(path, max_chars)
        if file_type == "xlsx":
            return _extract_xlsx(path, max_chars)
        raw = path.read_bytes()
        text = _clean_text(_decode_bytes(raw))
    except GuidedFileError:
        raise
    except Exception as e:
        logger.warning("文件提取失败: path=%s, type=%s, err=%s", path, file_type, e)
        raise GuidedFileError("文件无法打开或已损坏(加密文档暂不支持)。") from e
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def _extract_pdf(path: Path, max_chars: int) -> tuple[str, bool]:
    import fitz  # type: ignore[import-untyped]

    try:
        doc = fitz.open(path)
    except Exception as e:
        raise GuidedFileError("PDF 无法打开或已损坏(加密 PDF 暂不支持)。") from e
    if doc.needs_pass:
        doc.close()
        raise GuidedFileError("PDF 已加密, 暂不支持。")
    if doc.page_count > _PDF_MAX_PAGES:
        pages = doc.page_count
        doc.close()
        raise GuidedFileSecurityError(f"PDF 页数超出上限({pages} 页), 已拒收。")
    parts: list[str] = []
    total = 0
    truncated = False
    try:
        for page in doc:
            text = _clean_text(page.get_text())
            if not text:
                continue
            if total + len(text) > max_chars:
                parts.append(text[: max_chars - total])
                truncated = True
                break
            parts.append(text)
            total += len(text)
    finally:
        doc.close()
    full = "\n\n".join(parts)
    if len(full.strip()) < 30:
        raise GuidedFileError("该 PDF 没有可提取的文字层(可能是扫描件), 暂不支持。")
    return full, truncated


def _extract_docx(path: Path, max_chars: int) -> tuple[str, bool]:
    from docx import Document  # type: ignore[import-untyped]

    doc = Document(str(path))
    parts: list[str] = []
    total = 0
    truncated = False
    for para in doc.paragraphs:
        if para.text.strip():
            parts.append(para.text)
            total += len(para.text)
            if total > max_chars:
                truncated = True
                break
    if not truncated:
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    line = "\t".join(cells)
                    parts.append(line)
                    total += len(line)
                    if total > max_chars:
                        truncated = True
                        break
            if truncated:
                break
    text = _clean_text("\n".join(parts))
    return text[:max_chars], truncated or len(text) > max_chars


def _extract_xlsx(path: Path, max_chars: int) -> tuple[str, bool]:
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    wb = load_workbook(str(path), data_only=True, read_only=True)
    parts: list[str] = []
    total = 0
    truncated = False
    try:
        for sheet in wb.worksheets:
            parts.append(f"【工作表: {sheet.title}】")
            for row in sheet.iter_rows(values_only=True):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if not cells:
                    continue
                line = "\t".join(cells)
                parts.append(line)
                total += len(line)
                if total > max_chars:
                    truncated = True
                    break
            if truncated:
                break
    finally:
        wb.close()
    text = _clean_text("\n".join(parts))
    return text[:max_chars], truncated or len(text) > max_chars


# ---------------------------------------------------------------------------
# 分节(read_file_section 的路由表; 纯函数)
# ---------------------------------------------------------------------------

_HEADING_ENDINGS = "。！？；：!?;:,，、"
_MAX_SECTIONS = 400


def build_sections(text: str, section_chars: int) -> list[dict]:
    """把正文按段落边界切成 ~section_chars 的分节, 返回 [{index,label,start,end}]。

    label 启发式: 节首行短且不带句读(像标题)则用作 label, 否则"第 N 节"。
    """
    sections: list[dict] = []
    pos = 0
    length = len(text)
    while pos < length and len(sections) < _MAX_SECTIONS:
        end = min(pos + section_chars, length)
        if end < length:
            # 尽量在段落/行边界收口
            nl = text.rfind("\n", pos + section_chars // 2, end + section_chars // 2)
            if nl > pos:
                end = min(nl + 1, length)
        chunk = text[pos:end]
        first_line = chunk.strip().splitlines()[0].strip() if chunk.strip() else ""
        if first_line and len(first_line) <= 30 and not first_line.endswith(tuple(_HEADING_ENDINGS)):
            label = first_line
        else:
            label = f"第 {len(sections) + 1} 节"
        sections.append({"index": len(sections), "label": label, "start": pos, "end": end})
        pos = end
    return sections


def read_section(file_row: GuidedDraftFile, section_index: int) -> tuple[str, dict | None]:
    """按分节索引读取原文片段, 返回 (文本, 节信息); 越界抛 GuidedFileError。"""
    sections = file_row.sections_json or []
    if section_index < 0 or section_index >= len(sections):
        raise GuidedFileError(f"分节序号越界(共 {len(sections)} 节)。")
    sec = sections[section_index]
    text = (file_row.extracted_text or "")[sec["start"] : sec["end"]]
    return text, sec


# ---------------------------------------------------------------------------
# AI 消化(功能点 file_digest)
# ---------------------------------------------------------------------------


def _chunk_for_digest(text: str, chunk_chars: int, max_chunks: int) -> list[str]:
    """把提取文本切为消化分段; 超过 max_chunks 时等距采样(保证覆盖首尾)。"""
    if chunk_chars <= 0:
        return [text]
    chunks: list[str] = []
    for start in range(0, len(text), chunk_chars):
        chunks.append(text[start : start + chunk_chars])
    if len(chunks) <= max_chunks:
        return chunks
    if max_chunks <= 1:
        return [chunks[0]]
    step = (len(chunks) - 1) / (max_chunks - 1)
    picked = [chunks[round(i * step)] for i in range(max_chunks)]
    return picked


def _truncated_note(truncated: bool) -> str:
    return " (exceeded the length cap; only the leading part was analyzed)" if truncated else ""


@traced_resource("attachment", "row")
async def _digest_file(db: AsyncSession, user_id: UUID, row: GuidedDraftFile) -> FileDigestAIResponse:
    """消化提取文本为最终 digest(短文件单发, 长文件 map-reduce)。"""
    settings = get_settings()
    text = row.extracted_text or ""
    note = _truncated_note(row.truncated)
    chunks = _chunk_for_digest(text, settings.guided_file_digest_chunk_chars, settings.guided_file_digest_max_chunks)

    if len(chunks) <= 1:
        prompt = FILE_DIGEST_SYSTEM_PROMPT.format(
            filename=row.filename,
            file_type=FILE_TYPE_LABELS.get(row.file_type, row.file_type),
            char_count=row.char_count,
            truncated_note=note,
            content=text,
        )
        return await resolve_and_call_ai_json(
            db=db,
            user_id=user_id,
            function_point="file_digest",
            messages=[{"role": "system", "content": prompt}],
            schema=FileDigestAIResponse,
            temperature=0.3,
        )

    async def summarize(idx: int, chunk: str) -> str:
        prompt = FILE_CHUNK_SUMMARY_SYSTEM_PROMPT.format(chunk_index=f"{idx + 1}/{len(chunks)}", content=chunk)
        data = await resolve_and_call_ai_json(
            db=db,
            user_id=user_id,
            function_point="file_digest",
            messages=[{"role": "system", "content": prompt}],
            schema=FileChunkSummaryAIResponse,
            temperature=0.3,
        )
        return (data.summary or "").strip()

    summaries = await asyncio.gather(*(summarize(i, c) for i, c in enumerate(chunks)))
    merged_input = "\n\n".join(f"[Segment {i + 1}/{len(chunks)}]\n{s}" for i, s in enumerate(summaries) if s)
    prompt = FILE_DIGEST_MERGE_SYSTEM_PROMPT.format(
        filename=row.filename,
        file_type=FILE_TYPE_LABELS.get(row.file_type, row.file_type),
        char_count=row.char_count,
        truncated_note=note,
        chunk_count=len(chunks),
        chunk_summaries=merged_input,
    )
    return await resolve_and_call_ai_json(
        db=db,
        user_id=user_id,
        function_point="file_digest",
        messages=[{"role": "system", "content": prompt}],
        schema=FileDigestAIResponse,
        temperature=0.3,
    )


def _normalize_digest(data: FileDigestAIResponse) -> tuple[str, str]:
    """规范化 digest 产物, 返回 (digest, summary_line)。"""
    digest = (data.digest or "").strip()[: _DIGEST_MAX_CHARS * 2]
    summary = " ".join((data.summary_line or "").split())[:100]
    if not summary:
        summary = digest.splitlines()[0][:100] if digest else "已完成内容理解。"
    return digest, summary


# ---------------------------------------------------------------------------
# 处理管线 worker
# ---------------------------------------------------------------------------


async def _update_file(file_id: UUID, mutator: Callable, attempt: int | None = None) -> bool:
    """fresh session 载行并执行 mutator(返回 False 表示行已消失, 放弃写入)。"""
    from app.core.database import async_session_factory
    from app.services.generation_jobs import generation_jobs

    async with async_session_factory() as db:
        initial = await db.get(GuidedDraftFile, file_id)
        if initial is None:
            return False
        await generation_jobs.lock(db, initial.user_id)
        row = (
            await db.execute(
                select(GuidedDraftFile)
                .where(GuidedDraftFile.id == file_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None or row.deleted_at is not None or (attempt is not None and row.attempts != attempt):
            return False
        mutator(row)
        if row.status in ("ready", "failed"):
            await generation_jobs.finish_resource(
                db, row.user_id, f"attachment:{row.id}", cancelled=row.status != "ready"
            )
        await db.commit()
        return True


async def _fail_file(file_id: UUID, message: str, attempt: int | None = None) -> None:
    def mutate(row: GuidedDraftFile) -> None:
        if row.status in PROCESSING_STATUSES:
            row.status = "failed"
            row.error_message = message[:500]

    await _update_file(file_id, mutate, attempt)


@worker_action("attachment")
async def _process_file_worker(file_id: UUID, draft_id: UUID, user_id: UUID) -> None:
    """单文件处理: 提取 -> 消化 -> ready/failed(全程墙钟上限, 尽力落状态)。"""
    from app.core.database import async_session_factory

    settings = get_settings()
    async with async_session_factory() as db:
        initial = await db.get(GuidedDraftFile, file_id)
        if initial is None or initial.deleted_at is not None:
            return
        attempt = initial.attempts
    try:
        async with asyncio.timeout(settings.guided_file_process_timeout_seconds):
            await _extract_phase(file_id, draft_id, attempt)
            from app.services.generation_jobs import generation_jobs

            async with generation_jobs.active_resource(user_id, f"attachment:{file_id}"):
                await _digest_phase(file_id, draft_id, user_id, attempt)
        async with async_session_factory() as db:
            row = await db.get(GuidedDraftFile, file_id)
            if row is not None:
                logger.info(
                    "文件素材理解完成: file=%s, name=%s, status=%s, chars=%d",
                    file_id,
                    row.filename,
                    row.status,
                    row.char_count,
                )
    except asyncio.CancelledError:
        return
    except TimeoutError:
        logger.warning("文件素材处理超时: file=%s", file_id)
        await _fail_file(file_id, "文件理解超时, 请点击重试。", attempt)
    except GuidedFileSecurityError as e:
        await record_security_event_for_file(file_id, e.kind, str(e))
        await _fail_file(file_id, str(e), attempt)
    except GuidedFileError as e:
        await _fail_file(file_id, str(e), attempt)
    except Exception as e:
        logger.exception("文件素材处理失败: file=%s", file_id)
        await _fail_file(file_id, f"文件理解失败({str(e)[:120]}), 请点击重试。", attempt)


async def _extract_phase(file_id: UUID, draft_id: UUID, attempt: int | None = None) -> None:
    """下载原始文件 -> 本地提取 -> 分节 -> status=digesting。"""
    from app.core.database import async_session_factory

    settings = get_settings()
    async with async_session_factory() as db:
        row = await db.get(GuidedDraftFile, file_id, populate_existing=True)
        if (
            row is None
            or row.deleted_at is not None
            or row.status != "parsing"
            or (attempt is not None and row.attempts != attempt)
        ):
            return
        if row.draft_id:
            draft = await db.get(GuidedOutlineDraft, row.draft_id)
            if draft is None or draft.status != "active":
                return
        storage_key = row.storage_key
        file_type = row.file_type
        if not storage_key or row.original_purged:
            raise GuidedFileError("原始文件已不存在, 请删除后重新上传。")

    backend = get_storage_backend(settings.guided_file_oss_prefix)
    tmp_path: str | None = None
    local_path = backend.get_local_path(storage_key)
    if local_path is None:
        with tempfile.NamedTemporaryFile(suffix=f".{file_type}", delete=False) as tmp:
            tmp_path = tmp.name
        await backend.download(storage_key, tmp_path)
        local_path = tmp_path
    try:
        text, truncated = await asyncio.to_thread(
            _extract_text, Path(local_path), file_type, settings.guided_file_extract_max_chars
        )
    finally:
        if tmp_path:
            with contextlib.suppress(OSError):
                Path(tmp_path).unlink(missing_ok=True)

    if not text.strip():
        raise GuidedFileError("未能从文件中提取到有效文本。")
    sections = build_sections(text, settings.guided_file_section_chars)

    def mutate(row: GuidedDraftFile) -> None:
        row.extracted_text = text
        row.char_count = len(text)
        row.truncated = truncated
        row.sections_json = sections
        row.status = "digesting"

    await _update_file(file_id, mutate, attempt)


async def _digest_phase(file_id: UUID, draft_id: UUID, user_id: UUID, attempt: int | None = None) -> None:
    """AI 消化 -> ready / failed(不合规)。"""
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        row = await db.get(GuidedDraftFile, file_id, populate_existing=True)
        if (
            row is None
            or row.deleted_at is not None
            or row.status != "digesting"
            or (attempt is not None and row.attempts != attempt)
        ):
            return
        if row.draft_id:
            draft = await db.get(GuidedOutlineDraft, row.draft_id)
            if draft is None or draft.status != "active":
                return
        data = await _digest_file(db, user_id, row)

    if not data.compliant:
        reason = (data.refusal_reason or "").strip() or "文件内容不符合规范, 无法用于学习。"
        raise GuidedFileSecurityError(reason, kind="compliance_reject")
    digest, summary = _normalize_digest(data)
    if not digest:
        raise GuidedFileError("未能生成有效的内容摘要, 请点击重试。")

    def mutate(row: GuidedDraftFile) -> None:
        row.digest = digest
        row.digest_summary = summary
        row.status = "ready"
        row.error_message = None

    await _update_file(file_id, mutate, attempt)


# ---------------------------------------------------------------------------
# 恢复 / 重试 / 读取 / 删除 / 备注
# ---------------------------------------------------------------------------


async def recover_stale_files(db: AsyncSession, draft: GuidedOutlineDraft) -> bool:
    """读取不改变制作状态；独立恢复循环以任务互斥和真实超时处理所有会话的附件。"""
    return False


async def retry_file(db: AsyncSession, draft_id: UUID, file_id: UUID) -> GuidedDraftFile:
    """重置失败文件的处理状态并重新派发(路由 commit 后调 dispatch_file_processing)。

    Raises:
        LookupError: 文件不存在。
        GuidedFileError: 状态不可重试。
    """
    from app.services.generation_jobs import generation_jobs

    initial = await load_draft_file(db, draft_id, file_id)
    if initial is None:
        raise LookupError
    await generation_jobs.lock(db, initial.user_id)
    row = await load_draft_file(db, draft_id, file_id, lock=True)
    if row is None:
        raise LookupError
    if row.status != "failed":
        raise GuidedFileError("该文件当前不能重试。")
    if not row.storage_key or row.original_purged:
        raise GuidedFileError("原始文件已不存在, 请删除后重新上传。")
    await generation_jobs.reserve_attempt(
        db, row.user_id, "attachment", f"attachment:{row.id}", context={"file_id": str(row.id)}
    )
    row.status = "parsing"
    row.error_message = None
    row.attempts += 1
    await db.flush()
    return row


async def load_files(db: AsyncSession, draft_id: UUID) -> list[GuidedDraftFile]:
    result = await db.execute(
        select(GuidedDraftFile)
        .where(GuidedDraftFile.draft_id == draft_id, GuidedDraftFile.deleted_at.is_(None))
        .order_by(GuidedDraftFile.created_at, GuidedDraftFile.id)
    )
    return list(result.scalars().all())


async def load_draft_file(
    db: AsyncSession, draft_id: UUID, file_id: UUID, *, lock: bool = False
) -> GuidedDraftFile | None:
    stmt = select(GuidedDraftFile)
    if lock:
        stmt = stmt.with_for_update()
    result = await db.execute(
        stmt.where(
            GuidedDraftFile.id == file_id, GuidedDraftFile.draft_id == draft_id, GuidedDraftFile.deleted_at.is_(None)
        ).execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def set_file_note(db: AsyncSession, draft_id: UUID, file_id: UUID, note: str) -> GuidedDraftFile:
    """写素材补充说明(空串清除)。Raises LookupError: 文件不存在。"""
    row = await load_draft_file(db, draft_id, file_id, lock=True)
    if row is None:
        raise LookupError
    row.user_note = note.strip()[:200] or None
    await db.flush()
    return row


async def tombstone_file(db: AsyncSession, row: GuidedDraftFile) -> None:
    """Keep the historical filename while removing all readable content."""
    if row.deleted_at is not None:
        return
    row.deleted_at = now()
    row.attempts += 1
    row.extracted_text = None
    row.sections_json = None
    row.digest = None
    row.digest_summary = None
    row.user_note = None
    row.error_message = None
    await queue_original_deletion(db, row.storage_key, row.id)


async def delete_file(db: AsyncSession, draft_id: UUID, file_id: UUID) -> str:
    """兼容旧端点：保留删除标记与名称，清理原文。Raises LookupError。"""
    from app.services.generation_jobs import generation_jobs

    initial = await load_draft_file(db, draft_id, file_id)
    if initial is not None:
        await generation_jobs.lock(db, initial.user_id)
        await generation_jobs.finish_resource(db, initial.user_id, f"attachment:{file_id}", cancelled=True)
    row = await load_draft_file(db, draft_id, file_id, lock=True)
    if row is None:
        raise LookupError
    filename = row.filename
    await tombstone_file(db, row)
    await db.flush()
    logger.info("文件素材已删除: file=%s, name=%s", file_id, filename)
    return filename


# ---------------------------------------------------------------------------
# 安全审计(file_security_events, 独立会话提交)
# ---------------------------------------------------------------------------


async def record_security_event(
    user_id: UUID,
    filename: str,
    sha256: str | None,
    kind: str,
    reason: str,
) -> None:
    """写一条文件安全拒绝事件(独立会话提交, 尽力而为)。

    拒绝路径的主事务通常会回滚(路由 400), 审计必须独立存活; 写失败只记日志,
    绝不反过来阻塞拒绝本身。
    """
    from app.core.database import async_session_factory
    from app.models.file_security import FileSecurityEvent

    logger.warning(
        "文件安全拒绝: user=%s, kind=%s, file=%s, sha256=%s, reason=%s",
        user_id,
        kind,
        filename,
        (sha256 or "")[:12],
        reason,
    )
    try:
        async with async_session_factory() as db:
            db.add(
                FileSecurityEvent(
                    user_id=user_id,
                    filename=filename[:255],
                    sha256=sha256,
                    kind=kind,
                    reason=reason[:500],
                )
            )
            await db.commit()
    except Exception:
        logger.warning("文件安全审计写入失败(忽略): user=%s, kind=%s", user_id, kind, exc_info=True)


async def record_security_event_for_file(file_id: UUID, kind: str, reason: str) -> None:
    """处理期安全拒绝的审计: 从落库行取 user/filename/sha256 后写事件。"""
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        row = await db.get(GuidedDraftFile, file_id)
    if row is None:
        return
    await record_security_event(row.user_id, row.filename, row.sha256, kind, reason)


async def queue_original_deletion(db: AsyncSession, storage_key: str | None, attachment_id: UUID | None = None) -> None:
    if storage_key:
        await db.execute(
            insert(PendingStorageDeletion)
            .values(storage_key=storage_key, attachment_id=attachment_id)
            .on_conflict_do_nothing()
        )


async def _delete_queued_object(db: AsyncSession, key: str) -> None:
    from datetime import timedelta

    job = await db.scalar(
        select(PendingStorageDeletion)
        .where(PendingStorageDeletion.storage_key == key, PendingStorageDeletion.retry_at <= func.now())
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return
    try:
        await get_storage_backend(get_settings().guided_file_oss_prefix).delete(key)
    except Exception:
        logger.warning("原件删除失败，将重试", exc_info=True)
        job.retry_at = func.now() + timedelta(minutes=2)
    else:
        if job.attachment_id:
            await db.execute(
                update(GuidedDraftFile)
                .where(GuidedDraftFile.id == job.attachment_id, GuidedDraftFile.storage_key == key)
                .values(original_purged=True, storage_key=None)
            )
        await db.delete(job)


async def process_storage_deletions(db: AsyncSession) -> None:
    """只处理已提交的删除意图；删除对象可重复，成功后再清除引用。"""
    keys = list(
        await db.scalars(
            select(PendingStorageDeletion.storage_key)
            .where(PendingStorageDeletion.retry_at <= func.now())
            .order_by(PendingStorageDeletion.retry_at, PendingStorageDeletion.storage_key)
            .limit(100)
        )
    )
    for key in keys:
        await _delete_queued_object(db, key)
        await db.commit()


async def purge_files_for_user(db: AsyncSession, user_id: UUID) -> int:
    """注销事务内登记所有附件原件的删除请求，独立于业务行级联。"""
    result = await db.execute(select(GuidedDraftFile).where(GuidedDraftFile.user_id == user_id))
    rows = list(result.scalars().all())
    for row in rows:
        await queue_original_deletion(db, row.storage_key, row.id)
    return len(rows)


async def purge_files_for_drafts(db: AsyncSession, draft_ids: list[UUID]) -> int:
    """草稿清理: 删除草稿行前清除其素材的原始对象。"""
    if not draft_ids:
        return 0
    result = await db.execute(select(GuidedDraftFile).where(GuidedDraftFile.draft_id.in_(draft_ids)))
    rows = list(result.scalars().all())
    for row in rows:
        await queue_original_deletion(db, row.storage_key, row.id)
    return len(rows)


# ---------------------------------------------------------------------------
# Agent 工具数据面
# ---------------------------------------------------------------------------


def file_state_line(row: GuidedDraftFile) -> str:
    """草稿状态快照中的单文件行(供 render_draft_state 使用; 纯函数)。"""
    label = FILE_TYPE_LABELS.get(row.file_type, row.file_type)
    parts = [f"id={row.id} 《{row.filename}》 ({label}"]
    if row.char_count:
        parts.append(f", {row.char_count} chars")
    if row.truncated:
        parts.append(", truncated")
    line = "".join(parts) + f", status={row.status})"
    if row.status == "ready" and row.digest_summary:
        line += f' "{row.digest_summary}"'
    if row.status == "failed" and row.error_message:
        line += f" error: {row.error_message}"
    if row.user_note:
        line += f" [note: {row.user_note}]"
    return line


@worker_action("attachment")
async def _recover_orphan_attachment(identity: UUID, user_id: UUID) -> None:
    from datetime import timedelta

    from app.core.clock import real_now
    from app.core.database import async_session_factory
    from app.services.generation_jobs import generation_jobs

    stale_before = real_now() - timedelta(seconds=get_settings().guided_file_process_timeout_seconds + 60)
    async with async_session_factory() as db:
        await generation_jobs.lock(db, user_id)
        row = await db.get(GuidedDraftFile, identity, populate_existing=True, with_for_update=True)
        if row is None or row.status not in PROCESSING_STATUSES or row.updated_at >= stale_before:
            return
        row.status, row.error_message = "failed", RECOVERY_ERROR
        await generation_jobs.finish_resource(db, user_id, f"attachment:{identity}", cancelled=True)
        await db.commit()


async def recover_orphan_attachments() -> None:
    """真实超时后回收孤儿任务，并与制作进程共用互斥。"""
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        records = (
            await db.execute(
                select(GuidedDraftFile.id, GuidedDraftFile.user_id).where(
                    GuidedDraftFile.status.in_(PROCESSING_STATUSES),
                    GuidedDraftFile.deleted_at.is_(None),
                )
            )
        ).all()
    for identity, user_id in records:
        await _recover_orphan_attachment(identity, user_id)
