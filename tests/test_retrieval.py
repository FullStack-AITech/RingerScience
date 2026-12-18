from app.models import ContentType


def test_most_relevant_record_is_ranked_first(retriever):
    results = retriever.search("oncology booth at ESMO", ContentType.TWITTER, limit=3)

    assert results[0].record.record_id == "tw-2"
    assert results == sorted(results, key=lambda item: -item.score)


def test_results_are_limited_to_the_requested_content_type(retriever):
    results = retriever.search("migraine", ContentType.PRESS_RELEASE, limit=5)

    assert [item.record.record_id for item in results] == ["pr-1"]


def test_reposted_copy_is_returned_once(retriever):
    results = retriever.search("migraine headache", ContentType.TWITTER, limit=5)

    assert [item.record.record_id for item in results] == ["tw-1"]


def test_unrelated_query_returns_nothing(retriever):
    assert retriever.search("quantum computing", ContentType.TWITTER, limit=5) == []
