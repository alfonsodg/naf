"""Reading pages of the single frontend: the entry list and one entry (#66).

NAF is the only interface; the reader answers through its API. Every action is
a plain form post that redirects back to a local page, so the pages work
without JavaScript.
"""

from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.adapters.miniflux.client import MinifluxClient
from app.core.config import settings as app_settings
from app.core.exceptions import MinifluxAPIError
from app.core.ports.feed_reader import FeedReader
from app.db.session import get_session
from app.routers.ui_reading_support import (
    READER_ERROR,
    READING_NOTICES,
    entry_view,
    list_filters,
    optional_int,
    page_links,
    safe_next,
)
from app.routers.ui_support import field, not_found, render
from app.services.collector import normalize_entry, normalize_feed
from app.services.feed_folders import FeedFolderStore
from app.services.reading import entries_page, mark_all_read, set_starred
from app.services.relations import related_entries

router = APIRouter()
SessionDep = Annotated[Session, Depends(get_session)]


def _reader() -> FeedReader:
    """Build the reader adapter for one request."""
    return MinifluxClient()


@router.get("/read", response_model=None)
async def reading_list(request: Request, session: SessionDep) -> Response:
    """List entries with the reading filters; unread entries by default."""
    store = FeedFolderStore(session)
    query, state, page = list_filters(request.query_params)
    size = app_settings.reading_page_size
    reader = _reader()
    try:
        entries, total = await entries_page(reader, store, query, limit=size, offset=(page - 1) * size)
        feeds = [normalize_feed(feed) for feed in await reader.list_feeds()]
        categories = await reader.list_categories()
    except MinifluxAPIError:
        return render(request, "reading.html", _empty(state, READER_ERROR), status_code=502)
    context: dict[str, Any] = {
        "entries": entries,
        "total": total,
        "state": state,
        "feeds": feeds,
        "categories": categories,
        "folders": store.folders(),
        "pages": page_links(state, page, total, size),
        "here": str(request.url.path) + ("?" + str(request.url.query) if request.url.query else ""),
        "notice": READING_NOTICES.get(request.query_params.get("notice", "")),
        "error": READER_ERROR if request.query_params.get("error") == "reader" else None,
    }
    return render(request, "reading.html", context)


@router.get("/read/{entry_id}", response_model=None)
async def reading_entry(entry_id: int, request: Request, session: SessionDep) -> Response:
    """Show one entry; opening it marks it read when the setting asks for it."""
    reader = _reader()
    try:
        raw = await reader.get_entry(entry_id)
        if app_settings.mark_read_on_view and raw.get("status") == "unread":
            await reader.update_entries_status([entry_id], "read")
            raw["status"] = "read"
    except MinifluxAPIError as exc:
        if exc.status_code == 404:
            return not_found(request, "No existe ninguna entrada con ese identificador.")
        return render(request, "entry.html", {"entry": None, "error": READER_ERROR}, status_code=502)
    context = {
        "entry": entry_view(normalize_entry(raw)),
        "related": related_entries(session, entry_id),
        "here": f"/read/{entry_id}",
        "error": None,
    }
    return render(request, "entry.html", context)


@router.post("/ui/entries/{entry_id}/status", response_model=None)
async def change_status(entry_id: int, request: Request) -> Response:
    """Set one entry read or unread and go back."""
    form = await request.form()
    status = "read" if field(form, "status") == "read" else "unread"
    try:
        await _reader().update_entries_status([entry_id], status)
    except MinifluxAPIError:
        return _back("/read", "error=reader")
    return RedirectResponse(safe_next(field(form, "next")), status_code=303)


@router.post("/ui/entries/{entry_id}/star", response_model=None)
async def change_star(entry_id: int, request: Request) -> Response:
    """Star or unstar one entry and go back."""
    form = await request.form()
    try:
        await set_starred(_reader(), entry_id, field(form, "starred") == "1")
    except MinifluxAPIError:
        return _back("/read", "error=reader")
    return RedirectResponse(safe_next(field(form, "next")), status_code=303)


@router.post("/ui/entries/mark-all-read", response_model=None)
async def mark_scope_read(request: Request) -> Response:
    """Mark the current feed, category, or the whole account as read."""
    form = await request.form()
    feed_id = optional_int(field(form, "feed_id"))
    category_id = optional_int(field(form, "category_id"))
    try:
        await mark_all_read(_reader(), feed_id=feed_id, category_id=category_id)
    except MinifluxAPIError:
        return _back("/read", "error=reader")
    scope = {"feed_id": feed_id} if feed_id else {"category_id": category_id} if category_id else {}
    return RedirectResponse("/read?" + urlencode({**scope, "notice": "all-read"}), status_code=303)


def _empty(state: dict[str, str], error: str) -> dict[str, Any]:
    """Context of a list that could not be read."""
    return {
        "entries": [],
        "total": 0,
        "state": state,
        "feeds": [],
        "categories": [],
        "folders": [],
        "pages": {},
        "here": "/read",
        "notice": None,
        "error": error,
    }


def _back(path: str, query: str) -> RedirectResponse:
    """Return to a fixed local page carrying one notice or error code."""
    return RedirectResponse(f"{path}?{query}", status_code=303)
