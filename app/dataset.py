"""Reads the client-supplied workbook into HistoricalRecord objects.

Columns are matched by header name rather than position, and rows that cannot
be used (blank padding rows, missing text or link) are skipped and counted so
that a bad file is visible in the logs instead of failing silently.
"""

import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

from app.models import ContentType, HistoricalRecord

logger = logging.getLogger(__name__)

PRESS_RELEASE_SHEET = "Press releases"
TWITTER_SHEET = "Twitter"

_STATUS_ID = re.compile(r"/statuses/(\d+)")


def load_records(path: Path) -> list[HistoricalRecord]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        records = [
            *_read_sheet(workbook[PRESS_RELEASE_SHEET], _press_release_from_row),
            *_read_sheet(workbook[TWITTER_SHEET], _tweet_from_row),
        ]
    finally:
        workbook.close()

    unique = {record.record_id: record for record in records}
    logger.info("dataset loaded path=%s records=%d", path.name, len(unique))
    return list(unique.values())


def _read_sheet(sheet, build) -> list[HistoricalRecord]:
    rows = sheet.iter_rows(values_only=True)
    header = [_clean(cell).lower() for cell in next(rows)]
    records, skipped = [], 0
    for values in rows:
        row = {name: value for name, value in zip(header, values) if name}
        if not any(value not in (None, "") for value in row.values()):
            continue  # the sheets are padded with hundreds of blank rows
        record = build(row)
        if record is None:
            skipped += 1
        else:
            records.append(record)
    logger.info("sheet=%r usable=%d skipped=%d", sheet.title, len(records), skipped)
    return records


def _press_release_from_row(row: dict) -> HistoricalRecord | None:
    text, link = _clean(row.get("verbatim")), _clean(row.get("link"))
    if not text or not link:
        return None
    return HistoricalRecord(
        record_id="pr-" + hashlib.sha256(link.encode()).hexdigest()[:12],
        content_type=ContentType.PRESS_RELEASE,
        text=text,
        link=link,
        published_at=_as_datetime(row.get("date")),
        title=_clean(row.get("title")) or None,
        topics=_clean(row.get("topics")) or None,
        audience=_clean(row.get("audience")) or None,
    )


def _tweet_from_row(row: dict) -> HistoricalRecord | None:
    text, link = _clean(row.get("post copy")), _clean(row.get("link"))
    if not text or not link:
        return None
    # Replies ("@user ...") and retweets are not examples of the brand's own
    # publishing voice, so they are left out of the retrieval corpus.
    if text.startswith("@") or text.startswith("RT @"):
        return None
    status = _STATUS_ID.search(link)
    suffix = status.group(1) if status else hashlib.sha256(link.encode()).hexdigest()[:12]
    engagement = next(
        (value for name, value in row.items() if name.startswith("total engag")), None
    )
    return HistoricalRecord(
        record_id=f"tw-{suffix}",
        content_type=ContentType.TWITTER,
        text=text,
        link=link,
        published_at=_as_datetime(row.get("date")),
        topics=_clean(row.get("topics")) or None,
        audience=_clean(row.get("audience")) or None,
        engagement=engagement if isinstance(engagement, int) else None,
    )


def _clean(value) -> str:
    return str(value).strip() if value is not None else ""


def _as_datetime(value) -> datetime | None:
    return value if isinstance(value, datetime) else None
