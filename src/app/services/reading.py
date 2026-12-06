"""Reading operations shared by the entry API and the reading pages (#66).

NAF is the only frontend; the reader is an engine behind its API. This module
keeps the listing (including the NAF-owned folders), the star and mark-all
actions, and the sanitization of entry content in one place, so the API and the
pages never diverge.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import nh3

from app.core.ports.feed_reader import FeedReader
from app.services.collector import normalize_entry
from app.services.feed_folders import FeedFolderStore
from app.services.folder_entries import merged_page
from app.services.folder_lookup import feed_ids_for_folders

LINK_REL = "noopener noreferrer nofollow"


@dataclass(frozen=True)
class EntryQuery:
    """Every filter the entry list accepts; ``None`` means the filter is not applied."""

    folders: list[str] | None = None
    feed_id: int | None = None
    category_id: int | None = None
    search: str | None = None
    read: bool | None = None
    starred: bool | None = None
    published_after: datetime | None = None
    published_before: datetime | None = None
    tags: list[str] | None = field(default=None)
    newest_first: bool = False


async def entries_page(
    reader: FeedReader,
    store: FeedFolderStore,
    query: EntryQuery,
    *,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    """Return one page of normalized entries and the unpaginated total.

    A folder selection resolves the stored feed URLs to reader feeds and merges
    their entries in NAF, because the reader knows nothing about folders.
    ``newest_first`` sends an explicit order, since the reader's default is the
    order it stored the entries in.
    """
    filters: dict[str, Any] = {
        "search": query.search,
        "read": query.read,
        "starred": query.starred,
        "published_after": query.published_after,
        "published_before": query.published_before,
        "tags": query.tags,
    }
    if query.newest_first:
        filters.update(order="published_at", direction="desc")
    if query.folders:
        feed_ids = await feed_ids_for_folders(
            reader, store, query.folders, feed_id=query.feed_id, category_id=query.category_id
        )
        return await merged_page(reader, feed_ids, limit=limit, offset=offset, **filters)
    entries, total = await reader.get_entries_page(
        feed_id=query.feed_id, category_id=query.category_id, limit=limit, offset=offset, **filters
    )
    return [normalize_entry(entry) for entry in entries], total


async def set_starred(reader: FeedReader, entry_id: int, starred: bool) -> bool:
    """Make the star match ``starred`` and return the resulting state.

    The reader only toggles, so the current state is read first and the toggle
    is sent only on a change; sending the same value twice is a no-op.
    """
    entry = await reader.get_entry(entry_id)
    if bool(entry.get("starred")) != starred:
        await reader.toggle_bookmark(entry_id)
    return starred


async def mark_all_read(
    reader: FeedReader, *, feed_id: int | None = None, category_id: int | None = None
) -> dict[str, Any]:
    """Mark every entry of the narrowest given scope as read; none means the whole account."""
    if feed_id is not None:
        await reader.mark_feed_read(feed_id)
        return {"scope": "feed", "id": feed_id}
    if category_id is not None:
        await reader.mark_category_read(category_id)
        return {"scope": "category", "id": category_id}
    user = await reader.current_user()
    user_id = int(user["id"])
    await reader.mark_user_read(user_id)
    return {"scope": "account", "id": user_id}


def safe_content(html: str | None) -> str:
    """Sanitize entry content before it is rendered as HTML.

    The reader already sanitizes what it stores; this second pass keeps the
    page safe even if that ever changes. Scripts, frames, event handlers and
    ``javascript:`` URLs are removed, and every kept link gets a safe ``rel``.
    """
    if not html:
        return ""
    return nh3.clean(html, link_rel=LINK_REL)
