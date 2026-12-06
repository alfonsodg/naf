"""Source management of the single frontend: add, import, refresh, pause, delete (#66).

Every new feed goes through the same validating intake as the API, so a dead
feed is never added from the page either. Each action redirects back to the
sources page with a fixed notice or error code.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.adapters.http.feed_validator import HttpFeedValidator
from app.adapters.miniflux.client import MinifluxClient
from app.core.config import settings as app_settings
from app.core.exceptions import MinifluxAPIError
from app.core.ports.feed_reader import FeedReader
from app.db.session import get_session
from app.routers.ui_reading_support import READER_ERROR
from app.routers.ui_support import field, not_found, render
from app.services.collector import normalize_feed
from app.services.feed_documents import CandidateFeed, parse_opml, parse_url_list
from app.services.feed_folders import FeedFolderStore
from app.services.feed_intake import FeedIntake

router = APIRouter()
SessionDep = Annotated[Session, Depends(get_session)]


def _reader() -> FeedReader:
    """Build the reader adapter for one request."""
    return MinifluxClient()


def _intake(session: Session) -> FeedIntake:
    """Build the validating intake bound to the reader and the folder store."""
    return FeedIntake(MinifluxClient(), HttpFeedValidator(), FeedFolderStore(session))


@router.post("/ui/feeds", response_model=None)
async def add_feed(request: Request, session: SessionDep) -> Response:
    """Validate one feed URL and add it, optionally into a category."""
    form = await request.form()
    url = field(form, "feed_url").strip()
    if not url:
        return _sources("error=add-empty")
    category = field(form, "category").strip()
    candidate = CandidateFeed(url=url, categories=(category,) if category else ())
    return await _run_intake(session, [candidate])


@router.post("/ui/feeds/intake", response_model=None)
async def import_feeds(request: Request, session: SessionDep) -> Response:
    """Import a pasted URL list or an uploaded OPML file."""
    form = await request.form()
    upload = form.get("opml")
    try:
        if isinstance(upload, UploadFile) and upload.filename:
            raw = await upload.read(app_settings.feed_intake_max_bytes + 1)
            if len(raw) > app_settings.feed_intake_max_bytes:
                return _sources("error=intake-large")
            candidates = parse_opml(raw.decode("utf-8", errors="replace"))
        else:
            candidates = parse_url_list(field(form, "urls"))
    except ValueError:
        return _sources("error=intake-invalid")
    if not candidates:
        return _sources("error=intake-empty")
    return await _run_intake(session, candidates)


@router.post("/ui/feeds/{feed_id}/refresh", response_model=None)
async def refresh(feed_id: int) -> Response:
    """Ask the reader to poll one feed now."""
    try:
        await _reader().refresh_feed(feed_id)
    except MinifluxAPIError:
        return _sources("error=reader")
    return _sources("notice=refreshed")


@router.post("/ui/feeds/{feed_id}/pause", response_model=None)
async def toggle_pause(feed_id: int) -> Response:
    """Pause an active feed or resume a paused one; its entries are kept."""
    reader = _reader()
    try:
        feed = next((row for row in await reader.list_feeds() if int(row.get("id", 0)) == feed_id), None)
        if feed is None:
            return _sources("error=missing")
        paused = not bool(feed.get("disabled"))
        await reader.update_feed(feed_id, title=None, category_id=None, disabled=paused)
    except MinifluxAPIError:
        return _sources("error=reader")
    return _sources("notice=paused" if paused else "notice=resumed")


@router.get("/sources/{feed_id}/delete", response_model=None)
async def confirm_delete(feed_id: int, request: Request) -> Response:
    """Ask for confirmation, stating that the feed's entries are deleted too."""
    try:
        feeds = await _reader().list_feeds()
    except MinifluxAPIError:
        return render(request, "feed_delete.html", {"feed": None, "error": READER_ERROR}, status_code=502)
    feed = next((row for row in feeds if int(row.get("id", 0)) == feed_id), None)
    if feed is None:
        return not_found(request, "No existe ninguna fuente con ese identificador.")
    return render(request, "feed_delete.html", {"feed": normalize_feed(feed), "error": None})


@router.post("/ui/feeds/{feed_id}/delete", response_model=None)
async def delete(feed_id: int, request: Request) -> Response:
    """Delete one feed only when the confirmation form was sent."""
    form = await request.form()
    if field(form, "confirm") != "1":
        return _sources("error=delete-confirm")
    try:
        await _reader().delete_feed(feed_id)
    except MinifluxAPIError:
        return _sources("error=reader")
    return _sources("notice=deleted")


async def _run_intake(session: Session, candidates: list[CandidateFeed]) -> Response:
    """Send the candidates through the intake and report how many were added."""
    try:
        report = await _intake(session).add(candidates)
    except MinifluxAPIError:
        return _sources("error=reader")
    added = sum(1 for row in report["feeds"] if row.get("added"))
    if not added:
        return _sources("error=add-rejected")
    return _sources(f"notice=added&count={added}")


def _sources(query: str) -> RedirectResponse:
    """Return to the sources page carrying one fixed notice or error code."""
    return RedirectResponse(f"/sources?{query}", status_code=303)
