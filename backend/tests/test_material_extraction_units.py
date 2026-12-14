"""Source preservation, editable provenance and strict completion are independent of the DB."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.schemas.learning_material import MaterialBlock
from app.services.agent_runner import AgentError, AgentRunner
from app.services.attachment_processing import GuidedFileError
from app.services.learning_materials import validate_blocks
from app.services.material_extraction import extract_segments, source_block
from app.services.material_web import check_web_content
from fastapi import HTTPException


def test_docx_preserves_order_and_empty_cells(tmp_path):
    from docx import Document

    document = Document()
    document.add_paragraph("前文条件：只有满足甲才能使用乙。")
    table = document.add_table(rows=1, cols=3)
    table.cell(0, 0).text, table.cell(0, 2).text = "名称", "单位"
    document.add_paragraph("后文例外：丙不适用。")
    path = tmp_path / "source.docx"
    document.save(path)
    segments = extract_segments(path, "docx")
    assert [s["kind"] for s in segments] == ["text", "table", "text"]
    assert segments[1]["cells"] == [["名称", "", "单位"]]
    assert "例外" in segments[2]["text"]


def test_xlsx_preserves_coordinates_blanks_and_uncached_formula(tmp_path):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "基础练习"
    sheet.append(["名称", None, "单位", "结果"])
    sheet.append([3, None, "秒", "=A2*2"])
    path = tmp_path / "source.xlsx"
    book.save(path)
    segments = extract_segments(path, "xlsx")
    assert segments[0]["origin"] == "基础练习!A1:D2"
    assert segments[0]["cells"][0] == ["名称", "", "单位", "结果"]
    assert segments[0]["formulas"] == {"D2": "=A2*2"}
    assert "未计算公式" in segments[0]["cells"][1][3]


def test_limits_reject_instead_of_silently_truncating(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("资料条件与例外" * 20)
    with pytest.raises(GuidedFileError, match="未截断或抽样"):
        extract_segments(path, "txt", max_chars=20)


def test_web_anchors_and_text_keep_conditions(tmp_path):
    path = tmp_path / "source.web"
    path.write_text("# 适用范围\n\n仅在甲条件下使用乙。\n\n丙情况不适用。")
    segments = extract_segments(path, "web")
    assert "「适用范围」" in segments[1]["origin"]
    assert segments[-1]["text"] == "丙情况不适用。"


def test_edit_marks_user_revision_preserves_excluded_coverage_and_rejects_foreign_kp():
    kid = uuid4()
    sources = [
        {"id": f"s{i}", "origin": f"第 {i} 页", "text": f"原文{i}", "kind": "text", "cells": [], "formulas": {}}
        for i in (1, 2)
    ]
    row = SimpleNamespace(source_json=sources, blocks_json=[source_block(s) | {"status": "ready"} for s in sources])
    edited = MaterialBlock.model_validate(row.blocks_json[0] | {"text": "用户修改的规则", "kp_ids": [str(kid)]})
    result = validate_blocks([edited], row, {str(kid)})
    assert result[0]["provenance"] == "user"
    assert result[0]["origin"] == "第 1 页"
    assert result[1]["status"] == "excluded"
    assert {sid for b in result for sid in b["source_ids"]} == {"s1", "s2"}
    with pytest.raises(HTTPException, match="只能关联"):
        validate_blocks([edited], row, set())


def test_web_error_or_truncation_cannot_become_material():
    for body in ("工具调用失败", "请先登录，登录后查看全文"):
        with pytest.raises(HTTPException):
            check_web_content(body, 300_000)
    with pytest.raises(HTTPException) as error:
        check_web_content("x" * 101, 100)
    assert error.value.status_code == 413


@pytest.mark.asyncio
async def test_strict_completion_rejects_callback_failure_and_exhausted_repairs():
    response = MagicMock()
    response.choices[0].message.tool_calls = None
    response.choices[0].message.content = "无依据的结论"
    response.usage.total_tokens = 1
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=response)

    async def crash(_text):
        raise ValueError("校验器异常")

    with pytest.raises(AgentError, match="未交付"):
        await AgentRunner(client, "test").run(completion_check=crash, strict_completion=True)

    async def reject(_text):
        return ["资料不足"]

    with pytest.raises(AgentError, match="修复次数"):
        await AgentRunner(client, "test").run(completion_check=reject, strict_completion=True, max_completion_rounds=0)
