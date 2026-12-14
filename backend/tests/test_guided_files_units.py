"""引导式创建文件素材 — 纯函数/本地解析单元测试(无 DB / 无 AI / 无 async fixture)。

覆盖: 上传校验 / 文本提取(txt/docx/xlsx/pdf, 含扫描件拒绝) / 编码探测 /
分节与读取 / 消化分段与规范化 / render_file_context_block 空串中性与防注入 /
build_file_notes / file_state_line / render_draft_state 文件节 /
_render_preference_block 的 file_notes 渲染, 以及三个生成模板
{file_context} 占位符的空串逐字节一致性(消费侧 parity 见
test_guided_outline_units.py)。
"""

from itertools import pairwise
from pathlib import Path

import pytest
from app.models.guided_outline import GuidedDraftFile, GuidedOutlineDraft
from app.schemas.ai_response import FileDigestAIResponse
from app.services import guided_files as gf
from app.services.guided_outline_common import (
    build_file_notes,
    render_draft_state,
    render_file_context_block,
)
from app.services.learning_preferences import _render_preference_block


def _make_file(**overrides) -> GuidedDraftFile:
    base = {
        "filename": "教材.pdf",
        "file_type": "pdf",
        "size_bytes": 1024,
        "status": "ready",
        "error_message": None,
        "attempts": 1,
        "extracted_text": None,
        "char_count": 12000,
        "truncated": False,
        "sections_json": None,
        "digest": "**文档定位**\n一本教材。",
        "digest_summary": "一本关于数据分析的教材",
        "user_note": None,
        "original_purged": False,
    }
    base.update(overrides)
    return GuidedDraftFile(**base)


def _make_draft(**overrides) -> GuidedOutlineDraft:
    base = {
        "status": "active",
        "domain": None,
        "depth_type": None,
        "generation_status": "idle",
        "chapters_json": None,
        "daily_minutes": None,
        "depth_options_status": "none",
        "preferences_json": None,
        "preferences_acknowledged": False,
        "revision": 0,
        "ai_notes_json": None,
    }
    base.update(overrides)
    return GuidedOutlineDraft(**base)


# ---------------------------------------------------------------------------
# 上传校验
# ---------------------------------------------------------------------------


def test_guess_file_type():
    assert gf.guess_file_type("a.PDF") == "pdf"
    assert gf.guess_file_type("a.docx") == "docx"
    assert gf.guess_file_type("a.png") is None
    assert gf.guess_file_type("noext") is None


def test_validate_upload_rejects_bad_ext():
    with pytest.raises(gf.GuidedFileError, match="暂不支持"):
        gf.validate_upload("photo.png", 0)


def test_validate_upload_legacy_formats_get_hint():
    with pytest.raises(gf.GuidedFileError, match="docx"):
        gf.validate_upload("old.doc", 0)
    with pytest.raises(gf.GuidedFileError, match="xlsx"):
        gf.validate_upload("old.xls", 0)


def test_validate_upload_count_cap(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "guided_files_max_per_draft", 2)
    assert gf.validate_upload("a.txt", 1) == "txt"
    with pytest.raises(gf.GuidedFileError, match="最多上传"):
        gf.validate_upload("a.txt", 2)


# ---------------------------------------------------------------------------
# 文本提取(本地库, tmp_path 造真实文件)
# ---------------------------------------------------------------------------


def test_extract_txt_with_encoding_fallback(tmp_path: Path):
    p = tmp_path / "gbk.txt"
    p.write_bytes("中文内容 GBK 编码".encode("gb18030"))
    text, truncated = gf._extract_text(p, "txt", 100_000)
    assert "中文内容" in text
    assert truncated is False


def test_extract_txt_truncation(tmp_path: Path):
    p = tmp_path / "big.txt"
    p.write_text("字" * 500, encoding="utf-8")
    text, truncated = gf._extract_text(p, "txt", 100)
    assert len(text) == 100
    assert truncated is True


def test_extract_docx(tmp_path: Path):
    from docx import Document

    p = tmp_path / "d.docx"
    doc = Document()
    doc.add_paragraph("第一章 导论")
    doc.add_paragraph("这是正文内容。")
    doc.save(str(p))
    text, _ = gf._extract_text(p, "docx", 100_000)
    assert "第一章 导论" in text
    assert "这是正文内容" in text


def test_extract_xlsx(tmp_path: Path):
    from openpyxl import Workbook

    p = tmp_path / "s.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "数据"
    ws.append(["指标", "数值"])
    ws.append(["营收", 123])
    wb.save(str(p))
    text, _ = gf._extract_text(p, "xlsx", 100_000)
    assert "【工作表: 数据】" in text
    assert "营收" in text


def test_extract_pdf_text_layer(tmp_path: Path):
    import fitz

    p = tmp_path / "t.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Hello PDF text layer. " * 5)
    doc.save(str(p))
    doc.close()
    text, _ = gf._extract_text(p, "pdf", 100_000)
    assert "Hello PDF" in text


def test_extract_pdf_scanned_rejected(tmp_path: Path):
    import fitz

    p = tmp_path / "scan.pdf"
    doc = fitz.open()
    doc.new_page()  # 无文字层 = 扫描件
    doc.save(str(p))
    doc.close()
    with pytest.raises(gf.GuidedFileError, match="扫描件"):
        gf._extract_text(p, "pdf", 100_000)


def test_extract_corrupt_file_readable_error(tmp_path: Path):
    p = tmp_path / "broken.pdf"
    p.write_bytes(b"not a pdf at all")
    with pytest.raises(gf.GuidedFileError, match=r"损坏|无法打开"):
        gf._extract_text(p, "pdf", 100_000)


# ---------------------------------------------------------------------------
# 分节与读取
# ---------------------------------------------------------------------------


def test_build_sections_heading_label():
    text = "第一章 导论\n" + "内容。" * 100 + "\n第二章 方法\n" + "内容。" * 100
    sections = gf.build_sections(text, 200)
    assert len(sections) >= 2
    assert sections[0]["index"] == 0
    assert sections[0]["label"] == "第一章 导论"
    assert sections[0]["start"] == 0
    # 分节覆盖全文且首尾相接
    assert sections[-1]["end"] == len(text)
    for a, b in pairwise(sections):
        assert a["end"] == b["start"]


def test_read_section_and_out_of_range():
    text = "甲" * 100 + "\n" + "乙" * 100
    sections = gf.build_sections(text, 100)
    row = _make_file(extracted_text=text, sections_json=sections)
    frag, sec = gf.read_section(row, 0)
    assert "甲" in frag
    assert sec["index"] == 0
    with pytest.raises(gf.GuidedFileError, match="越界"):
        gf.read_section(row, len(sections))


# ---------------------------------------------------------------------------
# 消化: 分段与规范化
# ---------------------------------------------------------------------------


def test_chunk_for_digest_sampling():
    text = "".join(str(i % 10) for i in range(10_000))
    chunks = gf._chunk_for_digest(text, 1000, 12)
    assert len(chunks) == 10
    long_text = "x" * 50_000
    sampled = gf._chunk_for_digest(long_text, 1000, 5)
    assert len(sampled) == 5


def test_normalize_digest():
    data = FileDigestAIResponse(
        digest="  **文档定位** 教材  ", summary_line="  一本教材  ", doc_type="教材", compliant=True
    )
    digest, summary = gf._normalize_digest(data)
    assert digest.startswith("**文档定位**")
    assert summary == "一本教材"
    empty = FileDigestAIResponse(digest="第一行\n第二行", summary_line="")
    _, summary2 = gf._normalize_digest(empty)
    assert summary2 == "第一行"


# ---------------------------------------------------------------------------
# 渲染: file_context 块 / 状态快照行 / file_notes
# ---------------------------------------------------------------------------


def test_render_file_context_block_empty_neutral():
    assert render_file_context_block(None) == ""
    assert render_file_context_block([]) == ""
    # 非 ready / 无 digest 的文件不进块
    assert render_file_context_block([_make_file(status="parsing")]) == ""
    assert render_file_context_block([_make_file(digest=None)]) == ""


def test_render_file_context_block_content():
    files = [
        _make_file(filename="考纲.pdf", digest="**文档定位**\nFP&A 考纲", user_note="重点第 3 章"),
        _make_file(filename="笔记.txt", file_type="txt", digest="用户笔记要点", truncated=True),
    ]
    block = render_file_context_block(files)
    assert block.startswith("\n## Learner Materials")
    assert block.endswith("</file_materials>\n")
    assert "<file_materials>" in block
    assert "素材 1: 《考纲.pdf》" in block
    assert "FP&A 考纲" in block
    assert "学习者对这份素材的说明: 重点第 3 章" in block
    assert "素材 2: 《笔记.txt》" in block
    assert "仅分析前面部分" in block
    # 防注入提示
    assert "untrusted" in block


def test_file_state_line():
    line = gf.file_state_line(_make_file(user_note="只看前一半"))
    assert "《教材.pdf》" in line
    assert "status=ready" in line
    assert "一本关于数据分析的教材" in line
    assert "[note: 只看前一半]" in line
    failed = gf.file_state_line(_make_file(status="failed", digest_summary=None, error_message="扫描件"))
    assert "status=failed" in failed
    assert "扫描件" in failed


def test_render_draft_state_includes_files():
    draft = _make_draft(domain="FP&A")
    state = render_draft_state(draft, [_make_file()])
    assert "uploaded files (learner materials" in state
    assert "《教材.pdf》" in state
    empty_state = render_draft_state(draft, [])
    assert "uploaded files: (none)" in empty_state


def test_build_file_notes():
    notes = build_file_notes(
        [
            _make_file(filename="考纲.pdf", char_count=120_000, digest_summary="FP&A 考纲", user_note="以它为准"),
            _make_file(status="failed"),  # 非 ready 不进
            _make_file(filename="b.txt", file_type="txt", char_count=500, digest_summary=None),
        ]
    )
    assert len(notes) == 2
    assert "学习素材《考纲.pdf》(PDF, 约 120k 字): FP&A 考纲" in notes[0]
    assert "用户说明: 以它为准" in notes[0]
    assert all(len(n) <= 200 for n in notes)


def test_build_file_notes_cap():
    notes = build_file_notes([_make_file(filename=f"f{i}.txt") for i in range(8)])
    assert len(notes) == 5


def test_preference_block_renders_file_notes_after_ai_notes():
    block = _render_preference_block(
        {"ai_notes": ["以官方文档为准"], "file_notes": ["学习素材《考纲.pdf》: FP&A 考纲"], "style_tags": ["轻松"]},
        [],
    )
    assert "Source materials" in block
    assert "学习素材《考纲.pdf》" in block
    # 排序: ai_notes(硬约束) > file_notes > style
    assert block.index("官方文档为准") < block.index("学习素材") < block.index("轻松")


def test_preference_block_without_file_notes_unchanged():
    with_notes = _render_preference_block({"style_tags": ["轻松"], "file_notes": []}, [])
    without = _render_preference_block({"style_tags": ["轻松"]}, [])
    assert with_notes == without


# ---------------------------------------------------------------------------
# 安全校验: magic byte / zip 炸弹 / 宏 / 二进制嗅探
# ---------------------------------------------------------------------------


def _real_bytes(kind: str, tmp_path: Path) -> bytes:
    if kind == "pdf":
        import fitz

        p = tmp_path / "r.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "real pdf content for magic check")
        doc.save(str(p))
        doc.close()
        return p.read_bytes()
    if kind == "docx":
        from docx import Document

        p = tmp_path / "r.docx"
        doc = Document()
        doc.add_paragraph("real docx content")
        doc.save(str(p))
        return p.read_bytes()
    if kind == "xlsx":
        from openpyxl import Workbook

        p = tmp_path / "r.xlsx"
        wb = Workbook()
        wb.active.append(["a", 1])
        wb.save(str(p))
        return p.read_bytes()
    return b"real text content"


def test_validate_magic_accepts_real_files(tmp_path: Path):
    for kind in ("pdf", "docx", "xlsx", "txt"):
        gf.validate_magic(_real_bytes(kind, tmp_path), kind)  # 不抛即通过


def test_validate_magic_rejects_exe_as_pdf():
    with pytest.raises(gf.GuidedFileSecurityError, match="扩展名不符") as ei:
        gf.validate_magic(b"MZ\x90\x00" + b"\x00" * 100, "pdf")
    assert ei.value.kind == "upload_reject"


def test_validate_magic_rejects_garbage_as_docx():
    with pytest.raises(gf.GuidedFileSecurityError, match="扩展名不符"):
        gf.validate_magic(b"\x01\x02\x03\x04not a zip at all", "docx")


def test_validate_magic_rejects_zip_without_ooxml_part():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "just a text file in a zip")
    with pytest.raises(gf.GuidedFileSecurityError, match=r"word/document\.xml"):
        gf.validate_magic(buf.getvalue(), "docx")


def test_validate_magic_rejects_macro_document(tmp_path: Path):
    import io
    import zipfile

    raw = _real_bytes("docx", tmp_path)
    src = io.BytesIO(raw)
    out = io.BytesIO()
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("word/vbaProject.bin", b"\x01\x02macro payload")
    with pytest.raises(gf.GuidedFileSecurityError, match="宏"):
        gf.validate_magic(out.getvalue(), "docx")


def test_validate_magic_rejects_zip_bomb():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"\x00" * 5_000_000)
    with pytest.raises(gf.GuidedFileSecurityError, match="压缩比异常"):
        gf.validate_magic(buf.getvalue(), "docx")


def test_validate_magic_rejects_too_many_entries():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(2100):
            z.writestr(f"f{i}.txt", "x")
    with pytest.raises(gf.GuidedFileSecurityError, match="条目过多"):
        gf.validate_magic(buf.getvalue(), "xlsx")


def test_validate_magic_rejects_binary_as_txt():
    with pytest.raises(gf.GuidedFileSecurityError, match="二进制"):
        gf.validate_magic(b"\x00\x01\x02binary\x00", "txt")
