"""Application logic: retrieve, generate, then verify the references.

Nothing here knows about HTTP. The API layer translates these results and
exceptions into responses.
"""

import logging
from dataclasses import dataclass

from app.llm import GenerationRequest, LLMClient, LLMError
from app.models import ContentType
from app.retrieval import Retriever, ScoredRecord

logger = logging.getLogger(__name__)


class NoRelevantContentError(Exception):
    """Nothing in the historical content matched the prompt."""


class GenerationFailedError(Exception):
    """The LLM could not produce a usable, grounded draft."""


@dataclass(frozen=True)
class DraftResult:
    draft: str
    content_type: ContentType
    references: list[ScoredRecord]
    model: str


class DraftService:
    def __init__(self, retriever: Retriever, llm: LLMClient):
        self._retriever = retriever
        self._llm = llm

    def generate_draft(
        self, prompt: str, content_type: ContentType, max_references: int
    ) -> DraftResult:
        retrieved = self._retriever.search(prompt, content_type, max_references)
        if not retrieved:
            # The product promise is a *grounded* draft, so an ungrounded one is an error.
            raise NoRelevantContentError(
                f"No historical {content_type.value} content matched the prompt."
            )

        try:
            result = self._llm.generate(
                GenerationRequest(
                    instruction=prompt,
                    content_type=content_type,
                    sources=[item.record for item in retrieved],
                )
            )
        except LLMError as error:
            raise GenerationFailedError("The language model could not generate a draft.") from error

        # Reference accuracy: a reference is only returned if the model cited it
        # AND it is one of the records we actually supplied. Anything else the
        # model names is treated as a hallucinated citation and dropped.
        supplied = {item.record.record_id for item in retrieved}
        cited = set(result.cited_record_ids)
        unknown = cited - supplied
        if unknown:
            logger.warning("dropped citations not in retrieved set: %s", sorted(unknown))
        references = [item for item in retrieved if item.record.record_id in cited]
        if not result.text.strip() or not references:
            raise GenerationFailedError("The language model returned an ungrounded draft.")

        return DraftResult(
            draft=result.text,
            content_type=content_type,
            references=references,
            model=result.model,
        )
