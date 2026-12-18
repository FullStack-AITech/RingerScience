"""HTTP request and response contracts."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models import ContentType
from app.retrieval import ScoredRecord

EXCERPT_LENGTH = 240


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    prompt: str = Field(min_length=3, max_length=2000, description="What the draft should say.")
    content_type: ContentType = Field(description="'twitter' or 'press_release'.")
    max_references: int = Field(default=5, ge=1, le=10)

    @field_validator("content_type", mode="before")
    @classmethod
    def _normalise_content_type(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class Reference(BaseModel):
    record_id: str
    content_type: ContentType
    title: str | None
    link: str
    published_at: datetime | None
    excerpt: str
    relevance_score: float

    @classmethod
    def from_scored(cls, item: ScoredRecord) -> "Reference":
        record = item.record
        excerpt = record.text[:EXCERPT_LENGTH].rstrip()
        return cls(
            record_id=record.record_id,
            content_type=record.content_type,
            title=record.title,
            link=record.link,
            published_at=record.published_at,
            excerpt=excerpt + ("…" if len(record.text) > EXCERPT_LENGTH else ""),
            relevance_score=item.score,
        )


class DraftResponse(BaseModel):
    request_id: str
    content_type: ContentType
    draft: str
    references: list[Reference]
    model: str


class ErrorDetail(BaseModel):
    field: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: list[ErrorDetail] = []


class ErrorResponse(BaseModel):
    error: ErrorBody
