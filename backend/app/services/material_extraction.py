"""One-time, lossless source extraction with stable page/paragraph/cell anchors."""

from pathlib import Path

from app.services.attachment_processing import GuidedFileError, _decode_bytes


def extract_segments(path: Path, file_type: str, max_chars: int = 300_000, max_cells: int = 100_000) -> list[dict]:
    segments: list[dict] = []
    used = 0

    def add(label: str, text: str = "", *, cells=None, formulas=None, issue=None):
        nonlocal used
        if cells and any(len(row) > 100 or any(len(str(cell)) > 4000 for cell in row) for row in cells):
            raise GuidedFileError("表格列数或单元格内容超出整理上限，请拆分后上传；未截断入库。")
        used += len(text) + sum(len(str(c)) for row in cells or [] for c in row)
        if used > max_chars or len(segments) >= 2000:
            raise GuidedFileError("资料内容超出整理上限，请缩小范围或拆分后上传；未截断或抽样入库。")
        segments.append(
            {
                "id": f"s{len(segments) + 1}",
                "origin": label,
                "text": text,
                "kind": "table" if cells else "text",
                "cells": cells or [],
                "formulas": formulas or {},
                "issue": issue,
            }
        )

    def text_parts(text: str, label: str):
        for start in range(0, len(text), 2500):
            add(f"{label} · 字符 {start + 1}–{min(start + 2500, len(text))}", text[start : start + 2500])

    if file_type == "pdf":
        import fitz

        with fitz.open(path) as document:
            if document.needs_pass or document.page_count > 5000:
                raise GuidedFileError("PDF 已加密或页数超出上限。")
            for page_number, page in enumerate(document, 1):
                text = page.get_text().strip()
                if text:
                    text_parts(text, f"第 {page_number} 页")
                else:
                    add(f"第 {page_number} 页", issue="该页无可提取文字，请核对是否为扫描内容，或暂不采用。")
    elif file_type == "docx":
        from docx import Document
        from docx.table import Table

        document = Document(path)
        for index, item in enumerate(document.iter_inner_content(), 1):
            if isinstance(item, Table):
                rows = [[cell.text for cell in row.cells] for row in item.rows]
                for offset in range(0, len(rows), 40):
                    add(
                        f"第 {index} 项 · 表格行 {offset + 1}–{min(offset + 40, len(rows))}",
                        cells=rows[offset : offset + 40],
                    )
            elif item.text.strip():
                text_parts(item.text, f"第 {index} 段")
    elif file_type == "xlsx":
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter

        formulas_book = load_workbook(path, data_only=False, read_only=True)
        values_book = load_workbook(path, data_only=True, read_only=True)
        count = 0
        try:
            for sheet in formulas_book.worksheets:
                if sheet.max_column > 100 or sheet.max_row * sheet.max_column + count > max_cells:
                    raise GuidedFileError("工作表行列过多，请保留需要学习的范围后上传。")
                count += sheet.max_row * sheet.max_column
                rows, formulas, first_row = [], {}, 1
                cached_rows = values_book[sheet.title].iter_rows()
                for number, (source_row, cached_row) in enumerate(zip(sheet.iter_rows(), cached_rows, strict=True), 1):
                    row = []
                    for cell, cached in zip(source_row, cached_row, strict=True):
                        if cell.data_type == "f":
                            formulas[cell.coordinate] = cell.value
                            row.append(str(cached.value) if cached.value is not None else f"[未计算公式：{cell.value}]")
                        else:
                            row.append("" if cell.value is None else str(cell.value))
                    rows.append(row)
                    if len(rows) == 40 or number == sheet.max_row:
                        add(
                            f"{sheet.title}!A{first_row}:{get_column_letter(sheet.max_column)}{number}",
                            cells=rows,
                            formulas=formulas,
                            issue="部分公式没有计算结果，请补充或核对结果。"
                            if any(c.startswith("[未计算公式：") for r in rows for c in r)
                            else None,
                        )
                        rows, formulas, first_row = [], {}, number + 1
        finally:
            formulas_book.close()
            values_book.close()
    elif file_type == "web":
        text = _decode_bytes(path.read_bytes())
        heading = "网页正文"
        for index, paragraph in enumerate(text.split("\n\n"), 1):
            if not paragraph.strip():
                continue
            if paragraph.lstrip().startswith("#"):
                heading = paragraph.strip().lstrip("#").strip()[:100]
            text_parts(paragraph, f"「{heading}」 · 第 {index} 段")
    else:
        lines = _decode_bytes(path.read_bytes()).splitlines(keepends=True)
        current, first = "", 1
        for number, line in enumerate(lines, 1):
            if current and len(current) + len(line) > 2500:
                text_parts(current, f"第 {first}–{number - 1} 行")
                current, first = "", number
            current += line
        if current.strip():
            text_parts(current, f"第 {first}–{len(lines)} 行")
    if not segments or not any(s["text"].strip() or any(any(c for c in row) for row in s["cells"]) for s in segments):
        raise GuidedFileError("资料没有可提取的正文，本轮暂不支持图片或扫描件识别。")
    return segments


def source_block(segment: dict) -> dict:
    """The normalizer annotates content; it never rewrites or summarizes source facts."""
    return {
        "id": segment["id"],
        "kind": segment["kind"],
        "title": segment["origin"],
        "text": segment["text"],
        "cells": segment["cells"],
        "formulas": segment["formulas"],
        "source_ids": [segment["id"]],
        "origin": segment["origin"],
        "kp_ids": [],
        "target_names": [],
        "status": "needs_input" if segment.get("issue") else "pending",
        "issue": segment.get("issue"),
        "provenance": "source",
    }
