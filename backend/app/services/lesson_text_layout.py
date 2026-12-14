"""真实字体测量与保词换行；布局器与最终绘制共用同一结果。"""

import math
import re
from dataclasses import dataclass

from PIL import ImageFont

_TOKEN = re.compile(r"[A-Za-z0-9_./:%+µμ=<>-]+|[^\S\n]+|.")
_CLOSING = set("，。！？；：、）》】」』,.!?;:%")


@dataclass(frozen=True)
class TextLayout:
    lines: list[str]
    width: int
    height: int
    line_height: int


def measure_text(
    text: str, font: ImageFont.FreeTypeFont, width: float, protected_terms: list[str] | None = None
) -> TextLayout:
    lines: list[str] = []
    terms = sorted(set(protected_terms or []), key=lambda term: (-len(term), term))
    tokenizer = re.compile("|".join(re.escape(term) for term in terms) + "|" + _TOKEN.pattern) if terms else _TOKEN
    for paragraph in text.split("\n"):
        rows: list[list[str]] = [[]]
        for token in tokenizer.findall(paragraph):
            if font.getlength(token.strip()) > width:
                raise ValueError(f"完整术语{token.strip()!r}超过可用宽度，请缩短标签或使用更宽区域")
            if rows[-1] and font.getlength("".join([*rows[-1], token]).strip()) > width:
                # 标点与前一个字一起移到下一行，避免行首孤立标点。
                previous = rows[-1].pop() if token in _CLOSING and len(rows[-1]) > 1 else ""
                rows.append([previous] if previous else [])
            if rows[-1] or token.strip():
                rows[-1].append(token)
        # 平衡末行，避免只剩“容”之类的孤字；ASCII术语始终作为完整token移动。
        for index in range(len(rows) - 1, 0, -1):
            before, after = rows[index - 1], rows[index]
            while len(before) > 1:
                old_a, old_b = "".join(before).strip(), "".join(after).strip()
                candidate = "".join([before[-1], *after]).strip()
                shortened = "".join(before[:-1]).strip()
                if not shortened or shortened[-1] in "（《【「『(":
                    break
                if font.getlength(candidate) > width or font.getlength(old_b) >= font.getlength(old_a) * 0.65:
                    break
                if abs(font.getlength(shortened) - font.getlength(candidate)) >= abs(
                    font.getlength(old_a) - font.getlength(old_b)
                ):
                    break
                after.insert(0, before.pop())
        lines.extend("".join(row).strip() for row in rows)
    line_height = round(font.size * 1.4)
    glyph_height = max((font.getbbox(line)[3] - font.getbbox(line)[1] for line in lines if line), default=font.size)
    return TextLayout(
        lines=lines,
        width=math.ceil(max((font.getlength(line) for line in lines), default=0)),
        height=(len(lines) - 1) * line_height + glyph_height,
        line_height=line_height,
    )
