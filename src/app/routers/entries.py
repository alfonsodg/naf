"""Entry API: list, read, and update entries. Reader state is owned by Miniflux."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query

from app.core.exceptions import MinifluxAPIError
from app.routers.feeds import LimitQuery, PageQuery, SessionDep, _client, _invalid, _unavailable, _utc
from app.schemas.entries import EntryUpdateRequest, MarkAllReadRequest
from app.services.collector import normalize_entry
from app.services.feed_folders import FeedFolderStore
from app.services.reading import EntryQuery, entries_page, mark_all_read, set_starred

router = APIRouter()

TagsQuery = Annotated[
    list[str] | None,
    Query(description="Tag to match; repeat the parameter for several tags, and the reader requires all of them"),
]

FoldersQuery = Annotated[
    list[str] | None,
    Query(
        description=(
            "Stored folder to select; repeat the parameter for several folders, "
            "and a feed kept under two of them is read once"
        )
    ),
]


@router.get("/entries")
async def list_entries(
    session: SessionDep,
    folder: FoldersQuery = None,
    feed_id: int | None = None,
    category_id: int | None = None,
    page: PageQuery = 1,
    per_page: LimitQuery = 50,
    search: str | None = None,
    read: bool | None = None,
    starred: bool | None = None,
    published_after: datetime | None = None,
    published_before: datetime | None = None,
    tags: TagsQuery = None,
) -> dict[str, Any]:
    """List normalized entries preserving provenance, with pagination metadata.

    ``tags`` is forwarded as a repeated parameter and the reader requires an
    entry to carry every requested tag. A request without tags sends none.
    ``folder`` selects the feeds the intake stored under that folder and merges
    their entries: it combines with the other filters, an unknown folder answers
    an empty page, and pagination happens in NAF after the merge.
    """
    query = EntryQuery(
        folders=folder,
        feed_id=feed_id,
        category_id=category_id,
        search=search,
        read=read,
        starred=starred,
        published_after=_utc(published_after),
        published_before=_utc(published_before),
        tags=tags,
    )
    try:
        data, total = await entries_page(
            _client(), FeedFolderStore(session), query, limit=per_page, offset=(page - 1) * per_page
        )
    except MinifluxAPIError as exc:
        raise _unavailable(exc) from exc

    total_pages = (total + per_page - 1) // per_page if total else 0
    return {
        "data": data,
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
        },
    }


@router.get("/entries/{entry_id}")
async def read_entry(entry_id: Annotated[int, Path(ge=1)]) -> dict[str, Any]:
    """Return one entry with the same shape the list returns."""
    try:
        entry = await _client().get_entry(entry_id)
    except MinifluxAPIError as exc:
        raise _unavailable(exc) from exc
    return {"data": normalize_entry(entry)}


@router.patch("/entries/{entry_id}")
async def update_entry(entry_id: Annotated[int, Path(ge=1)], payload: EntryUpdateRequest) -> dict[str, Any]:
    """Set the read status, the star, or both, of one entry."""
    if payload.status is None and payload.starred is None:
        raise _invalid("ENTRY_UPDATE_EMPTY", "at least one of status or starred is required")
    reader = _client()
    data: dict[str, Any] = {"entry_id": entry_id}
    try:
        if payload.status is not None:
            data["status"] = payload.status
            data["updated"] = await reader.update_entries_status([entry_id], payload.status)
        if payload.starred is not None:
            data["starred"] = await set_starred(reader, entry_id, payload.starred)
    except MinifluxAPIError as exc:
        raise _unavailable(exc) from exc
    return {"data": data}


@router.post("/entries/mark-all-read")
async def mark_entries_read(payload: MarkAllReadRequest) -> dict[str, Any]:
    """Mark every entry of a feed, a category, or the whole account as read."""
    try:
        scope = await mark_all_read(_client(), feed_id=payload.feed_id, category_id=payload.category_id)
    except MinifluxAPIError as exc:
        raise _unavailable(exc) from exc
    return {"data": scope}
