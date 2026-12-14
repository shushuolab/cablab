"""朗读文本与文稿的映射；只调整英文标识符内部的下划线。"""

import re

_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9]*(?:_+[A-Za-z0-9]+)+(?![A-Za-z0-9_])")
_MARKDOWN_MARKERS = frozenset("`*#~")


def _alignment(text: str) -> tuple[str, list[int]]:
    # Markdown 过滤会删掉标记或将其换成空格；这些字符不参与字幕定位。
    positions = [i for i, char in enumerate(text) if not char.isspace() and char not in _MARKDOWN_MARKERS]
    return "".join(text[i] for i in positions), positions


class TtsText:
    def __init__(self, text: str) -> None:
        self.original = text
        self.spoken = _IDENTIFIER.sub(lambda match: match.group().replace("_", " "), text)

    def restore_subtitles(self, subtitles: list[dict]) -> list[dict]:
        """还原字幕里的下划线，保留服务端时间戳和其他排版。

        按全文中的出现位置匹配，区分 data_lock_waits 和原本的 data lock waits。
        无法对应时返回空列表，由播放器使用原文段落高亮兜底。
        """
        if self.spoken == self.original:
            return subtitles
        source, source_positions = _alignment(self.spoken)
        cursor = 0
        restored = []
        for sentence in subtitles:
            text = sentence["text"]
            target, target_positions = _alignment(text)
            start = source.find(target, cursor) if target else -1
            if start < 0:
                return []
            replacements = []
            for i in range(-1 if restored and start == cursor else 0, len(target) - 1):
                left, right = source_positions[start + i : start + i + 2]
                gap = self.original[left + 1 : right]
                if gap and all(char == "_" for char in gap) and self.spoken[left + 1 : right].isspace():
                    if i == -1:
                        # 服务端恰好在标识符内部拆句时，将边界下划线归到后句。
                        restored[-1]["text"] = restored[-1]["text"].rstrip()
                    replacements.append((target_positions[i] + 1 if i >= 0 else 0, target_positions[i + 1], gap))
            for left, right, gap in reversed(replacements):
                text = text[:left] + gap + text[right:]
            restored.append({**sentence, "text": text})
            cursor = start + len(target)
        return restored
