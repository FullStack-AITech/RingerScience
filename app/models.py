"""Domain types shared by the dataset loader, retriever, LLM client and service."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class ContentType(str, Enum):
    TWITTER = "twitter"
    PRESS_RELEASE = "press_release"


@dataclass(frozen=True)
class HistoricalRecord:
    """One historical post supplied by a client."""

    record_id: str  # stable, derived from the source link, so re-ingesting never duplicates
    content_type: ContentType
    text: str
    link: str
    published_at: datetime | None = None
    title: str | None = None  # press releases only
    topics: str | None = None
    audience: str | None = None
    engagement: int | None = None  # tweets only
