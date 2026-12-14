"""Server-owned receipts for source text actually read during a learning task."""

import hashlib
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class WebEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = Field(min_length=1, max_length=2000)
    text: str = Field(min_length=1, max_length=10000)
    fetched_at: AwareDatetime

    @property
    def reference(self) -> str:
        payload = f"{self.url}\n{self.fetched_at.isoformat()}\n{self.text}"
        return "web:" + hashlib.sha256(payload.encode()).hexdigest()

    @field_validator("url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("来源需要有效的 HTTP(S) 链接")
        return value
