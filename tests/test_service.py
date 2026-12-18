import pytest

from app.llm import GenerationResult
from app.models import ContentType
from app.service import DraftService, GenerationFailedError


class ScriptedLLM:
    """Returns whatever citations the test tells it to."""

    def __init__(self, cited_record_ids):
        self._cited = cited_record_ids

    def generate(self, request):
        return GenerationResult(text="A draft.", cited_record_ids=self._cited, model="scripted")


def test_citations_the_model_invents_are_not_returned_as_references(retriever):
    service = DraftService(retriever, ScriptedLLM(["tw-1", "tw-does-not-exist"]))

    result = service.generate_draft("migraine awareness", ContentType.TWITTER, max_references=5)

    assert [item.record.record_id for item in result.references] == ["tw-1"]


def test_draft_with_no_valid_citations_is_rejected(retriever):
    service = DraftService(retriever, ScriptedLLM(["tw-does-not-exist"]))

    with pytest.raises(GenerationFailedError):
        service.generate_draft("migraine awareness", ContentType.TWITTER, max_references=5)
