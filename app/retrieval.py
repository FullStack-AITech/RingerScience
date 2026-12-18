"""Keyword retrieval over historical records.

BM25 is implemented directly (about forty lines) so the service has no search
dependency. The production design replaces this class with a hybrid
lexical + vector query behind the same `Retriever` interface.
"""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Protocol, Sequence

from app.models import ContentType, HistoricalRecord

_URL = re.compile(r"https?://\S+")
_TOKEN = re.compile(r"[a-z0-9]+")
# Common English words plus the instruction words people use when asking for a draft
# ("write a tweet about ..."), none of which say anything about the topic.
_STOPWORDS = frozenset(
    "a about all an and are as at be been but by can do for from has have how i if in into is it "
    "its like more not of on or our so than that the their them there these they this to up us "
    "was we were what when which who will with you your "
    "write draft create generate post tweet press release announce announcing".split()
)


def tokenize(text: str) -> list[str]:
    words = _TOKEN.findall(_URL.sub(" ", text.lower()))
    return [word for word in words if len(word) > 1 and word not in _STOPWORDS]


@dataclass(frozen=True)
class ScoredRecord:
    record: HistoricalRecord
    score: float


class Retriever(Protocol):
    def search(self, query: str, content_type: ContentType, limit: int) -> list[ScoredRecord]:
        """Return up to `limit` records of `content_type`, most relevant first."""
        ...


class BM25Retriever:
    """In-memory BM25 with one index per content type.

    Indexing per type keeps term statistics comparable: a 280-character tweet
    and a 30,000-character press release would otherwise distort each other's
    length normalisation.
    """

    def __init__(self, records: Sequence[HistoricalRecord], k1: float = 1.5, b: float = 0.75):
        self._indexes = {
            content_type: _Index(
                [record for record in records if record.content_type == content_type], k1, b
            )
            for content_type in ContentType
        }

    def search(self, query: str, content_type: ContentType, limit: int) -> list[ScoredRecord]:
        return self._indexes[content_type].search(query, limit)


class _Index:
    def __init__(self, records: list[HistoricalRecord], k1: float, b: float):
        self._records = records
        self._k1, self._b = k1, b
        self._postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._lengths: list[int] = []
        for position, record in enumerate(records):
            tokens = tokenize(" ".join(filter(None, [record.title, record.text, record.topics])))
            self._lengths.append(len(tokens))
            for term, frequency in Counter(tokens).items():
                self._postings[term].append((position, frequency))
        self._average_length = sum(self._lengths) / len(self._lengths) if records else 0.0

    def search(self, query: str, limit: int) -> list[ScoredRecord]:
        scores: dict[int, float] = defaultdict(float)
        total = len(self._records)
        for term in set(tokenize(query)):
            postings = self._postings.get(term, [])
            if not postings:
                continue
            idf = math.log(1 + (total - len(postings) + 0.5) / (len(postings) + 0.5))
            for position, frequency in postings:
                norm = 1 - self._b + self._b * self._lengths[position] / self._average_length
                scores[position] += idf * frequency * (self._k1 + 1) / (frequency + self._k1 * norm)

        ranked = sorted(scores.items(), key=lambda item: (-item[1], self._records[item[0]].record_id))
        results, seen_texts = [], set()
        for position, score in ranked:
            record = self._records[position]
            # The same copy is often posted several times; return it once.
            fingerprint = " ".join(tokenize(record.text))
            if fingerprint in seen_texts:
                continue
            seen_texts.add(fingerprint)
            results.append(ScoredRecord(record=record, score=round(score, 4)))
            if len(results) == limit:
                break
        return results
