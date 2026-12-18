from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.llm import MockLLMClient
from app.main import create_app
from app.models import ContentType, HistoricalRecord
from app.retrieval import BM25Retriever
from app.service import DraftService


def tweet(record_id: str, text: str) -> HistoricalRecord:
    return HistoricalRecord(
        record_id=record_id,
        content_type=ContentType.TWITTER,
        text=text,
        link=f"http://twitter.com/abbvie/statuses/{record_id.removeprefix('tw-')}",
        published_at=datetime(2023, 5, 1),
    )


@pytest.fixture
def records() -> list[HistoricalRecord]:
    return [
        tweet("tw-1", "Migraine is more than a headache. Hear from people living with #migraine."),
        tweet("tw-2", "Visit our booth at #ESMO2023 to meet our #oncology experts."),
        tweet("tw-3", "We reported strong third-quarter financial results today."),
        # Same copy as tw-1, posted again with a different tracking link.
        tweet("tw-4", "Migraine is more than a headache. Hear from people living with #migraine. https://t.co/x"),
        HistoricalRecord(
            record_id="pr-1",
            content_type=ContentType.PRESS_RELEASE,
            title="AbbVie Announces Positive Phase 3 Migraine Results",
            text="AbbVie today announced positive topline results from a Phase 3 migraine study.",
            link="https://news.abbvie.com/news/press-releases/migraine-results.htm",
            published_at=datetime(2023, 6, 1),
        ),
    ]


@pytest.fixture
def retriever(records) -> BM25Retriever:
    return BM25Retriever(records)


@pytest.fixture
def client(retriever):
    with TestClient(create_app(DraftService(retriever, MockLLMClient()))) as test_client:
        yield test_client
