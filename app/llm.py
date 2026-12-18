"""The LLM boundary.

The service depends only on `LLMClient`. A real provider adapter implements
the same method; nothing else in the application changes.
"""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Protocol, Sequence

from app.models import ContentType, HistoricalRecord

TWEET_LIMIT = 280
_HASHTAG = re.compile(r"#\w+")


class LLMError(Exception):
    """The provider failed or returned something unusable."""


@dataclass(frozen=True)
class GenerationRequest:
    instruction: str  # what the user asked for
    content_type: ContentType
    sources: Sequence[HistoricalRecord]  # the only records the model may cite


@dataclass(frozen=True)
class GenerationResult:
    text: str
    cited_record_ids: list[str]  # ids the model says it drew on; verified by the service
    model: str


class LLMClient(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResult: ...


class MockLLMClient:
    """Deterministic stand-in for a provider. Output is clearly labelled as mock."""

    model = "mock-llm-v1"

    def generate(self, request: GenerationRequest) -> GenerationResult:
        if request.content_type is ContentType.TWITTER:
            text = self._tweet(request)
        else:
            text = self._press_release(request)
        return GenerationResult(
            text=text,
            cited_record_ids=[source.record_id for source in request.sources],
            model=self.model,
        )

    @staticmethod
    def _tweet(request: GenerationRequest) -> str:
        hashtags = Counter(
            tag for source in request.sources for tag in _HASHTAG.findall(source.text)
        )
        suffix = " " + " ".join(tag for tag, _ in hashtags.most_common(2)) if hashtags else ""
        prefix = "[MOCK DRAFT] "
        room = TWEET_LIMIT - len(prefix) - len(suffix)
        body = request.instruction.strip()
        if len(body) > room:
            body = body[: room - 1].rstrip() + "…"
        return f"{prefix}{body}{suffix}"

    @staticmethod
    def _press_release(request: GenerationRequest) -> str:
        instruction = request.instruction.strip().rstrip(".")
        models = "\n".join(
            f"- {source.title or source.record_id} ({source.record_id})"
            for source in request.sources
        )
        return (
            f"[MOCK DRAFT] FOR IMMEDIATE RELEASE\n\n"
            f"Headline: {instruction}\n\n"
            f"Body: a real model would write the announcement here, following the structure "
            f"and tone of the {len(request.sources)} historical press releases below.\n\n"
            f"Modelled on:\n{models}"
        )
