"""Turn a report request into the ordered entries the generator receives.

The reader is queried once per requested feed, once per feed of a stored folder,
once per requested category, or once for the whole reader. The pages are
deduplicated by reader identifier and ordered newest first; an entry without a
publication date is kept and placed last, because an undated entry is never
dropped.

A selection larger than the cap keeps the oldest entries of the period and the
reader is asked for them in that order. The report cursor then stops at the
newest entry kept, so the next "since the last one" report starts with the
entries this one left out instead of skipping them.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.ports.feed_reader import FeedReader
from app.schemas.reports import ReportCreateRequest
from app.services.collector import normalize_entry
from app.services.feed_folders import FeedFolderStore
from app.services.folder_lookup import feed_ids_for_folders

READER_ORDER = "published_at"
READER_DIRECTION = "asc"


@dataclass(frozen=True)
class Selection:
    """The entries a report keeps and how many the period matched in the reader."""

    entries: list[dict[str, Any]]
    matched: int

    @property
    def omitted(self) -> int:
        """Entries the period matched that the cap left out."""
        return max(self.matched - len(self.entries), 0)


async def select_entries(
    reader: FeedReader,
    request: ReportCreateRequest,
    start: datetime,
    end: datetime,
    limit: int,
    store: FeedFolderStore,
) -> Selection:
    """Read the requested selection, deduplicate it, and cap it at ``limit``.

    The cap keeps the oldest dated entries and the result is ordered newest first.

    A request that names folders resolves them to reader feeds through the NAF
    record, exactly as the entry list does. An unknown folder selects no feed,
    so the report is stored as no news instead of reading the whole reader.
    """
    if request.feed_ids:
        targets: list[tuple[int | None, int | None]] = [(feed_id, None) for feed_id in request.feed_ids]
    elif request.folders:
        feed_ids = await feed_ids_for_folders(reader, store, request.folders)
        targets = [(feed_id, None) for feed_id in feed_ids]
    elif request.category_ids:
        targets = [(None, category_id) for category_id in request.category_ids]
    else:
        targets = [(None, None)]

    collected: list[dict[str, Any]] = []
    matched = 0
    for feed_id, category_id in targets:
        filters: dict[str, Any] = {
            "feed_id": feed_id,
            "category_id": category_id,
            "limit": limit,
            "offset": 0,
            "search": request.search,
            "published_after": start,
            "published_before": end,
            "tags": request.tags,
            "order": READER_ORDER,
            "direction": READER_DIRECTION,
        }
        if request.read is not None:
            filters["read"] = request.read
        if request.starred is not None:
            filters["starred"] = request.starred
        entries, total = await reader.get_entries_page(**filters)
        matched += total
        collected.extend(project(entry) for entry in entries)
    unique = deduplicate(collected)
    return Selection(entries=_oldest(unique, limit), matched=max(matched, len(unique)))


def _oldest(entries: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep the oldest dated entries up to ``limit``, then undated ones, newest first.

    ``entries`` arrives newest first with undated entries last, so the oldest
    dated ones sit at the end of the dated block.
    """
    dated = [entry for entry in entries if published_at(entry) is not None]
    undated = [entry for entry in entries if published_at(entry) is None]
    kept = dated[-limit:] if limit < len(dated) else dated
    return kept + undated[: max(limit - len(kept), 0)]


def project(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the NAF entry shape from a reader entry or an already-projected one.

    The reader adapter returns its own document; the generator needs the
    normalized shape with ``entry_id`` and a flat feed title.
    """
    return entry if "entry_id" in entry else normalize_entry(entry)


def deduplicate(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop repeated reader identifiers and order the selection newest first."""
    seen: set[Any] = set()
    unique: list[dict[str, Any]] = []
    for entry in entries:
        key = entry.get("entry_id")
        if key is None or key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    unique.sort(key=sort_key, reverse=True)
    return unique


def sort_key(entry: dict[str, Any]) -> tuple[bool, datetime]:
    """Order dated entries first and undated ones last."""
    published = published_at(entry)
    if published is None:
        return False, datetime.min.replace(tzinfo=UTC)
    return True, published


def published_at(entry: dict[str, Any]) -> datetime | None:
    """Read the publication instant of a normalized entry as aware UTC."""
    value = entry.get("published_at")
    if isinstance(value, datetime):
        return utc(value)
    if isinstance(value, str) and value:
        try:
            return utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def utc(value: datetime) -> datetime:
    """Return the instant in UTC, reading a naive value as already UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
