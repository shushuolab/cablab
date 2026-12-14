"""Explicit temporary web-source import. Saved learning never fetches the URL again."""

import asyncio
import hashlib
import ipaddress
import re
import socket
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models.chat_attachment import ChatAttachment
from app.services import attachment_processing as processing
from app.services.storage import get_storage_backend
from app.services.web_tools import web_fetch


async def validate_public_url(url: str) -> str:
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError
        if parsed.port not in (None, 80, 443):
            raise ValueError
        addresses = await asyncio.to_thread(
            socket.getaddrinfo,
            parsed.hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            0,
            socket.SOCK_STREAM,
        )
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError
    except (ValueError, OSError):
        raise HTTPException(422, "请输入可公开访问的 HTTP 或 HTTPS 网页链接") from None
    return url.strip()


def check_web_content(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) > max_chars:
        raise HTTPException(413, "网页正文超出整理上限，请缩小范围或保存所需正文后上传")
    if len(text) < 40 or text.startswith(
        ("网页抓取失败", "工具调用失败", "联网工具", "未配置", "MCP", "无效的", "抓取成功, 但")
    ):
        raise HTTPException(422, "暂时无法读取网页正文，请更换链接，或将正文保存为 TXT、Word 后上传")
    if len(text) < 300 and any(s in text for s in ("登录后查看全文", "请先登录", "需要登录才能", "付费后阅读")):
        raise HTTPException(422, "该页面需要登录或付费，未收录正文；可上传你能访问的正文文件")
    return text


async def import_link(db, ctx, url: str) -> ChatAttachment:
    settings = get_settings()
    url = await validate_public_url(url)
    # Reading is temporary and does not normalize, adopt or publish a material.
    text = check_web_content(
        await web_fetch(url, max_chars=settings.guided_file_extract_max_chars + 1),
        settings.guided_file_extract_max_chars,
    )
    await processing.lock_attachment_owner(db, ctx.parent_id)
    count = await db.scalar(
        select(func.count())
        .select_from(ChatAttachment)
        .where(getattr(ChatAttachment, ctx.field) == ctx.parent_id, ChatAttachment.deleted_at.is_(None))
    )
    if count >= settings.guided_files_max_per_draft:
        raise HTTPException(409, "本次对话最多使用 10 份附件或网页资料")
    heading = re.search(r"^#{1,6}\s+(.+)$", text, re.MULTILINE)
    title = (heading.group(1) if heading else urlsplit(url).hostname)[:255]
    identity = uuid4()
    data = text.encode("utf-8")
    key = f"{ctx.parent_id}/{identity}.web"
    await get_storage_backend(settings.guided_file_oss_prefix).upload(key, data)
    row = ChatAttachment(
        id=identity,
        **{ctx.field: ctx.parent_id},
        user_id=ctx.user_id,
        filename=title,
        file_type="web",
        source_url=url,
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        status="ready",
        attempts=1,
        extracted_text=text,
        char_count=len(text),
        truncated=False,
        sections_json=processing.build_sections(text, settings.guided_file_section_chars),
        digest=text[:2000],
        digest_summary="已读取当前网页正文，尚未纳入后续学习。",
    )
    db.add(row)
    await db.flush()
    return row
