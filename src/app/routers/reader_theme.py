"""Route that dresses the Miniflux reader with the NAF design (#65)."""

from typing import Any

from fastapi import APIRouter, HTTPException

from app.adapters.miniflux.client import MinifluxClient
from app.core.config import settings as app_settings
from app.core.exceptions import MinifluxAPIError
from app.core.ports.feed_reader import FeedReader
from app.schemas.errors import error_body
from app.services.reader_theme import apply_reader_theme

router = APIRouter()


def _client() -> FeedReader:
    """Build the reader adapter for one request."""
    return MinifluxClient()


@router.put("/reader/theme")
async def apply_theme() -> dict[str, Any]:
    """Apply the NAF stylesheet, the system theme, and the link back to NAF.

    Idempotent: the same three settings are sent on every call.
    """
    try:
        applied = await apply_reader_theme(_client(), app_settings)
    except MinifluxAPIError as exc:
        raise HTTPException(status_code=502, detail=error_body("MINIFLUX_UNAVAILABLE", str(exc))) from exc
    return {"data": applied}
