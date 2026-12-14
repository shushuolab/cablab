"""Scoped hybrid retrieval over formatted text, with reusable content-hash embeddings."""

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.database import async_session_factory
from app.models.learning_material import MaterialEmbedding
from app.models.question import EMBEDDING_DIMENSIONS
from app.services.model_resolver import resolve_ai_call


class MaterialCalculation(BaseModel):
    reference: str = Field(max_length=180)
    cells: list[tuple[int, int]] = Field(
        min_length=1, max_length=200, description="One-based row/column within the returned block"
    )
    operation: Literal["sum", "average", "min", "max", "product", "difference", "ratio"]


def calculate(context, params: MaterialCalculation) -> str:
    block = context.blocks.get(params.reference)
    if not block or block["status"] != "ready" or block["kind"] != "table":
        raise ValueError("只能计算可用的已保存表格")
    values = []
    for row, column in params.cells:
        if row < 1 or column < 1:
            raise ValueError("行列从 1 开始")
        try:
            value = block["cells"][row - 1][column - 1].strip()
            if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value):
                raise ValueError("仅支持明确数值单元格；请先确认单位、百分数和公式结果")
            number = Decimal(value)
            if not number.is_finite() or abs(number.adjusted()) > 100:
                raise ValueError("数值超出计算范围")
            values.append(number)
        except (IndexError, InvalidOperation) as exc:
            raise ValueError("单元格位置或数值无效") from exc
    if params.operation in {"difference", "ratio"} and len(values) != 2:
        raise ValueError("差值或比值恰好需要两个单元格")
    if params.operation == "ratio" and not values[1]:
        raise ValueError("除数不能为零")
    result = sum(values)
    if params.operation == "average":
        result /= len(values)
    elif params.operation in {"min", "max"}:
        result = (min if params.operation == "min" else max)(values)
    elif params.operation == "product":
        result = Decimal(1)
        for value in values:
            result *= value
    elif params.operation == "difference":
        result = values[0] - values[1]
    elif params.operation == "ratio":
        result = values[0] / values[1]
    context.observed.add(params.reference)
    return json.dumps(
        {
            "reference": params.reference,
            "cells": params.cells,
            "values": [str(v) for v in values],
            "operation": params.operation,
            "result": str(result),
        },
        ensure_ascii=False,
    )


async def search(context, query: str) -> list[dict]:
    from app.services.material_grounding import block_text

    blocks = [b for b in context.blocks.values() if b["status"] == "ready"]
    if not blocks:
        return []
    terms = set(re.findall(r"\w+", query.casefold())) | {query[i : i + 2] for i in range(max(0, len(query) - 1))}
    lexical = sorted(
        blocks, key=lambda b: sum(t in (b["title"] + block_text(b)).casefold() for t in terms), reverse=True
    )
    # Small scopes already fit the preloaded context; avoid paying for a redundant index.
    if len(blocks) <= 6:
        return lexical
    async with async_session_factory() as db:
        resolved = await resolve_ai_call(db, context.user_id, "text_embedding", temperature=0)
        model_key = hashlib.sha256(
            f"{resolved.client.base_url}:{resolved.model}:{EMBEDDING_DIMENSIONS}".encode()
        ).hexdigest()
        content, owners = {}, {}
        for block in blocks:
            text = block["title"] + "\n" + block_text(block)
            for start in range(0, len(text), 2000):
                part = text[start : start + 2000]
                key = hashlib.sha256(part.encode()).hexdigest()
                content[key] = part
                owners.setdefault(key, set()).add(block["reference"])
        cached = set(
            (
                await db.scalars(
                    select(MaterialEmbedding.content_hash).where(
                        MaterialEmbedding.user_id == context.user_id,
                        MaterialEmbedding.model_key == model_key,
                        MaterialEmbedding.content_hash.in_(content),
                    )
                )
            ).all()
        )
        missing = [key for key in content if key not in cached]
        for offset in range(0, len(missing), 32):
            keys = missing[offset : offset + 32]
            response = await resolved.client.with_options(max_retries=0).embeddings.create(
                model=resolved.model, input=[content[key] for key in keys], dimensions=EMBEDDING_DIMENSIONS
            )
            ordered = sorted(response.data, key=lambda item: item.index)
            if len(ordered) != len(keys) or any(len(item.embedding) != EMBEDDING_DIMENSIONS for item in ordered):
                raise ValueError("资料检索向量不完整")
            await db.execute(
                insert(MaterialEmbedding)
                .values(
                    [
                        {
                            "user_id": context.user_id,
                            "model_key": model_key,
                            "content_hash": key,
                            "embedding": item.embedding,
                        }
                        for key, item in zip(keys, ordered, strict=True)
                    ]
                )
                .on_conflict_do_nothing()
            )
            await db.commit()
        response = await resolved.client.with_options(max_retries=0).embeddings.create(
            model=resolved.model, input=query, dimensions=EMBEDDING_DIMENSIONS
        )
        vector = response.data[0].embedding
        # Exact search within this authorized set; no global nearest-neighbor results can enter.
        semantic = list(
            (
                await db.scalars(
                    select(MaterialEmbedding.content_hash)
                    .where(
                        MaterialEmbedding.user_id == context.user_id,
                        MaterialEmbedding.model_key == model_key,
                        MaterialEmbedding.content_hash.in_(content),
                    )
                    .order_by(MaterialEmbedding.embedding.cosine_distance(vector))
                    .limit(24)
                )
            ).all()
        )
    scores = {block["reference"]: 1 / (60 + rank) for rank, block in enumerate(lexical)}
    for rank, key in enumerate(semantic):
        for ref in owners[key]:
            scores[ref] += 1 / (60 + rank)
    return sorted(blocks, key=lambda b: scores[b["reference"]], reverse=True)[:6]
