import pytest

from app.config import dataset_path
from app.dataset import load_records
from app.models import ContentType

pytestmark = pytest.mark.skipif(
    not dataset_path().exists(), reason="provided dataset is not present"
)


@pytest.fixture(scope="module")
def loaded():
    return load_records(dataset_path())


def test_both_content_types_are_loaded_without_blank_rows(loaded):
    by_type = {content_type: 0 for content_type in ContentType}
    for record in loaded:
        by_type[record.content_type] += 1
        assert record.text and record.link

    assert by_type[ContentType.PRESS_RELEASE] == 225  # the sheet has 995 rows, 770 of them blank
    assert by_type[ContentType.TWITTER] > 900


def test_record_ids_are_unique_and_stable_across_loads(loaded):
    ids = [record.record_id for record in loaded]

    assert len(ids) == len(set(ids))
    assert ids == [record.record_id for record in load_records(dataset_path())]


def test_replies_are_excluded_from_the_corpus(loaded):
    assert not any(record.text.startswith("@") for record in loaded)
