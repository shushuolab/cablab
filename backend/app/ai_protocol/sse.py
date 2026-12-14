"""Small bounded SSE decoder shared by the worker and its trusted HTTP transport."""

import codecs
from dataclasses import dataclass


@dataclass
class SSEFrame:
    data: str | None
    event: str | None
    raw: str


class SSEDecoder:
    def __init__(self, max_event_bytes: int = 2 * 1024 * 1024):
        self.decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self.buffer = ""
        self.lines: list[str] = []
        self.size = 0
        self.limit = max_event_bytes

    def feed(self, value: bytes, *, final: bool = False) -> list[SSEFrame]:
        self.buffer += self.decoder.decode(value, final=final)
        frames = []
        while True:
            positions = [i for end in ("\r", "\n") if (i := self.buffer.find(end)) >= 0]
            if not positions:
                break
            index = min(positions)
            if self.buffer[index] == "\r" and index == len(self.buffer) - 1 and not final:
                break
            end = index + (2 if self.buffer[index : index + 2] == "\r\n" else 1)
            line, self.buffer = self.buffer[:index], self.buffer[end:]
            self.size += len(line.encode("utf-8")) + 1
            if self.size > self.limit:
                raise ValueError("SSE event too large")
            if line:
                self.lines.append(line)
            elif self.lines:
                frames.append(self.dispatch())
                self.size = 0
        if len(self.buffer.encode("utf-8")) + self.size > self.limit:
            raise ValueError("SSE event too large")
        if final and (self.buffer or self.lines):
            # A final unterminated data event is incomplete, never an implicit successful completion.
            raise ValueError("Incomplete SSE event")
        return frames

    def dispatch(self) -> SSEFrame:
        lines, self.lines = self.lines, []
        data, event = [], None
        for line in lines:
            key, sep, value = line.partition(":")
            if sep and value.startswith(" "):
                value = value[1:]
            if key == "data":
                data.append(value)
            elif key == "event":
                event = value
        return SSEFrame("\n".join(data) if data else None, event, "\n".join(lines) + "\n\n")
