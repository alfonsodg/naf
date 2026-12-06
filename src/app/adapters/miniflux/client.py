"""Miniflux reader adapter. Access is strictly through the REST API."""

import asyncio
from datetime import datetime
from typing import Any, cast

import httpx

from app.core.config import settings
from app.core.exceptions import MinifluxAPIError
from app.core.ports.feed_reader import FeedReader

_RETRYABLE_STATUS = {502, 503, 504}
_RETRY_DELAY_SECONDS = 0.25


class MinifluxClient(FeedReader):
    """Read-only Miniflux API client. Never touches Miniflux tables."""

    def __init__(self) -> None:
        self.base_url = settings.miniflux_url.rstrip("/")
        self.api_key = settings.miniflux_api_key
        self.timeout = settings.miniflux_timeout

    def _headers(self) -> dict[str, str]:
        """Build request headers including the API token."""
        return {"Content-Type": "application/json", "X-Auth-Token": self.api_key}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        content: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute one API call, normalizing transport and HTTP errors."""
        request_headers = self._headers()
        if headers:
            request_headers.update(headers)
        retries = max(0, settings.miniflux_max_retries)
        for attempt in range(retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.request(
                        method,
                        f"{self.base_url}{path}",
                        params=params,
                        json=json_body,
                        content=content,
                        headers=request_headers,
                    )
                    response.raise_for_status()
                    return response
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in _RETRYABLE_STATUS and attempt < retries:
                    await asyncio.sleep(_RETRY_DELAY_SECONDS * (attempt + 1))
                    continue
                # Miniflux explains refusals in the body ("fetcher: access forbidden"),
                # and that message is the only diagnostic the caller gets. Dropping it
                # would reduce every failure to a bare status code.
                detail = _error_message(exc.response)
                raise MinifluxAPIError(
                    f"Miniflux {path} returned {exc.response.status_code}" + (f": {detail}" if detail else ""),
                    status_code=exc.response.status_code,
                ) from exc
            except httpx.TransportError as exc:
                if attempt < retries:
                    await asyncio.sleep(_RETRY_DELAY_SECONDS * (attempt + 1))
                    continue
                raise MinifluxAPIError(f"Miniflux {path} request failed: {exc}") from exc
            except httpx.HTTPError as exc:
                raise MinifluxAPIError(f"Miniflux {path} request failed: {exc}") from exc
        raise MinifluxAPIError(f"Miniflux {path} request failed after {retries + 1} attempts")

    async def health(self) -> dict[str, Any]:
        """Return the Miniflux health status."""
        response = await self._request("GET", "/healthcheck")
        return {"status": response.text.strip() or "ok"}

    async def list_feeds(self) -> list[dict[str, Any]]:
        """List every configured feed."""
        response = await self._request("GET", "/v1/feeds")
        return cast(list[dict[str, Any]], response.json())

    async def get_entries(
        self,
        feed_id: int | None = None,
        limit: int = 100,
        offset: int = 0,
        category_id: int | None = None,
        starred: bool | None = None,
        read: bool | None = None,
        search: str | None = None,
        published_after: datetime | None = None,
        published_before: datetime | None = None,
        tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """List entries with optional filters."""
        entries, _ = await self.get_entries_page(
            feed_id=feed_id,
            limit=limit,
            offset=offset,
            category_id=category_id,
            starred=starred,
            read=read,
            search=search,
            published_after=published_after,
            published_before=published_before,
            tags=tags,
        )
        return entries

    async def get_entries_page(
        self,
        feed_id: int | None = None,
        limit: int = 100,
        offset: int = 0,
        category_id: int | None = None,
        starred: bool | None = None,
        read: bool | None = None,
        search: str | None = None,
        published_after: datetime | None = None,
        published_before: datetime | None = None,
        tags: list[str] | None = None,
        order: str | None = None,
        direction: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """List one page of entries and return it with the total count.

        Tags are sent as repeated parameters because the reader expects that
        form and combines them with AND. An absent filter sends nothing;
        ``order`` and ``direction`` are sent only when given.
        """
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if feed_id is not None:
            params["feed_id"] = feed_id
        if category_id is not None:
            params["category_id"] = category_id
        if starred is not None:
            params["starred"] = int(starred)
        if read is not None:
            params["status"] = "read" if read else "unread"
        if search:
            params["search"] = search
        if published_after is not None:
            params["published_after"] = int(published_after.timestamp())
        if published_before is not None:
            params["published_before"] = int(published_before.timestamp())
        if tags:
            params["tags"] = tags
        if order:
            params["order"] = order
        if direction:
            params["direction"] = direction

        response = await self._request("GET", "/v1/entries", params=params)
        payload = response.json()
        return cast(list[dict[str, Any]], payload.get("entries", [])), int(payload.get("total", 0))

    async def get_entry(self, entry_id: int) -> dict[str, Any]:
        """Fetch a single entry by id."""
        response = await self._request("GET", f"/v1/entries/{entry_id}")
        return cast(dict[str, Any], response.json())

    async def update_entries_status(self, entry_ids: list[int], status: str) -> bool:
        """Update the read status of one or more entries."""
        response = await self._request(
            "PUT",
            "/v1/entries",
            json_body={"entry_ids": entry_ids, "status": status},
        )
        return response.status_code == httpx.codes.NO_CONTENT

    async def current_user(self) -> dict[str, Any]:
        """Read the user the API token belongs to."""
        response = await self._request("GET", "/v1/me")
        return cast(dict[str, Any], response.json())

    async def toggle_bookmark(self, entry_id: int) -> bool:
        """Flip the star of one entry; the reader has no explicit set."""
        response = await self._request("PUT", f"/v1/entries/{entry_id}/bookmark")
        return response.status_code < httpx.codes.BAD_REQUEST

    async def mark_feed_read(self, feed_id: int) -> None:
        """Mark every entry of one feed as read."""
        await self._request("PUT", f"/v1/feeds/{feed_id}/mark-all-as-read")

    async def mark_category_read(self, category_id: int) -> None:
        """Mark every entry of one category as read."""
        await self._request("PUT", f"/v1/categories/{category_id}/mark-all-as-read")

    async def mark_user_read(self, user_id: int) -> None:
        """Mark every entry of one user as read."""
        await self._request("PUT", f"/v1/users/{user_id}/mark-all-as-read")

    async def export_opml(self) -> str:
        """Export all subscriptions as OPML."""
        response = await self._request("GET", "/v1/export")
        return response.text

    async def import_opml(self, opml_content: str) -> dict[str, Any]:
        """Import subscriptions from OPML."""
        response = await self._request(
            "POST",
            "/v1/import",
            content=opml_content,
            headers={"Content-Type": "text/xml"},
        )
        return cast(dict[str, Any], response.json())

    async def create_feed(
        self,
        feed_url: str,
        *,
        category_id: int | None = None,
        title: str | None = None,
        disabled: bool = False,
    ) -> dict[str, Any]:
        """Create one feed through the endpoint that parses it before storing.

        Unlike the OPML import, ``POST /v1/feeds`` fetches and parses the feed
        first, so a dead feed is refused instead of being stored silently.
        """
        body: dict[str, Any] = {"feed_url": feed_url, "disabled": disabled}
        if category_id is not None:
            body["category_id"] = category_id
        if title:
            body["title"] = title

        response = await self._request("POST", "/v1/feeds", json_body=body)
        payload = response.json()
        return payload if isinstance(payload, dict) else {"id": None}

    async def update_feed(
        self,
        feed_id: int,
        *,
        title: str | None = None,
        category_id: int | None = None,
        disabled: bool | None = None,
    ) -> dict[str, Any]:
        """Change a feed title, category, or enabled state.

        Every field is omitted when ``None``: Miniflux patches only the keys it
        receives, so an omitted boolean is never coerced to ``false``.
        """
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if category_id is not None:
            body["category_id"] = category_id
        if disabled is not None:
            body["disabled"] = disabled
        if not body:
            raise MinifluxAPIError("no feed fields to update")

        response = await self._request("PUT", f"/v1/feeds/{feed_id}", json_body=body)
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    async def list_categories(self) -> list[dict[str, Any]]:
        """List the reader categories."""
        response = await self._request("GET", "/v1/categories")
        return cast(list[dict[str, Any]], response.json())

    async def create_category(self, title: str) -> dict[str, Any]:
        """Create one category."""
        response = await self._request("POST", "/v1/categories", json_body={"title": title})
        return cast(dict[str, Any], response.json())

    async def refresh_feed(self, feed_id: int) -> bool:
        """Ask the reader to refresh one feed now."""
        response = await self._request("PUT", f"/v1/feeds/{feed_id}/refresh")
        return response.status_code == httpx.codes.NO_CONTENT

    async def delete_feed(self, feed_id: int) -> bool:
        """Remove one subscription from the reader."""
        response = await self._request("DELETE", f"/v1/feeds/{feed_id}")
        return response.status_code == httpx.codes.NO_CONTENT


def _error_message(response: httpx.Response) -> str:
    """Extract the reader's error message from a failed response body."""
    try:
        payload = response.json()
    except ValueError:
        return ""
    if isinstance(payload, dict):
        message = payload.get("error_message") or payload.get("error")
        if isinstance(message, str):
            return message
    return ""
