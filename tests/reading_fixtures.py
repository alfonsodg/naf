"""Reader double for the single-frontend tests (#66).

Nothing here is collected by pytest. The double keeps entries and feeds in
memory, honours the read and star changes it receives, and records every call
so a test can assert what NAF asked the reader to do.
"""

from typing import Any

from app.core.config import Settings
from app.core.exceptions import MinifluxAPIError


def settings_with(**overrides: Any) -> Settings:
    """Build settings with the deployment values a test does not care about."""
    base: dict[str, Any] = {
        "database_url": "postgresql://test:test@localhost:5432/naf_test",
        "miniflux_url": "http://localhost:8080",
        "miniflux_api_key": "test-token",
        **overrides,
    }
    return Settings(**base)


def raw_entry(entry_id: int, **overrides: Any) -> dict[str, Any]:
    """Build one entry in the reader's own shape."""
    entry: dict[str, Any] = {
        "id": entry_id,
        "url": f"https://example.test/{entry_id}",
        "title": f"Entrada {entry_id}",
        "author": "Autora",
        "published_at": "2026-11-23T09:00:00Z",
        "created_at": "2026-11-23T09:05:00Z",
        "changed_at": "2026-11-23T09:05:00Z",
        "status": "unread",
        "starred": False,
        "content": "<p>Contenido de la entrada.</p>",
        "reading_time": 2,
        "enclosures": [],
        "tags": ["ia"],
        "feed": {"id": 1, "title": "Alpha", "feed_url": "https://alpha.test/rss", "site_url": "https://alpha.test"},
    }
    entry.update(overrides)
    return entry


def raw_feed(feed_id: int, **overrides: Any) -> dict[str, Any]:
    """Build one feed in the reader's own shape."""
    feed: dict[str, Any] = {
        "id": feed_id,
        "title": f"Fuente {feed_id}",
        "feed_url": f"https://feed{feed_id}.test/rss",
        "site_url": f"https://feed{feed_id}.test",
        "disabled": False,
        "parsing_error_count": 0,
        "checked_at": "2026-11-23T09:00:00Z",
        "category": {"id": 1, "title": "Tecnología"},
    }
    feed.update(overrides)
    return feed


class ReadingReader:
    """In-memory reader that serves entries and feeds and applies changes."""

    def __init__(self, entries: list[dict[str, Any]] | None = None, feeds: list[dict[str, Any]] | None = None) -> None:
        self.entries = {entry["id"]: entry for entry in (entries or [])}
        self.feeds = {feed["id"]: feed for feed in (feeds or [])}
        self.calls: list[tuple[str, Any]] = []
        self.error: Exception | None = None

    def _check(self, name: str, argument: Any) -> None:
        """Record one call and raise the configured failure."""
        self.calls.append((name, argument))
        if self.error is not None:
            raise self.error

    def names(self) -> list[str]:
        """Return the called method names in order."""
        return [name for name, _ in self.calls]

    async def get_entries_page(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        """Return the entries matching the read and starred filters."""
        self._check("get_entries_page", kwargs)
        rows = list(self.entries.values())
        if kwargs.get("read") is not None:
            wanted = "read" if kwargs["read"] else "unread"
            rows = [row for row in rows if row["status"] == wanted]
        if kwargs.get("starred") is not None:
            rows = [row for row in rows if row["starred"] is kwargs["starred"]]
        return rows, len(rows)

    async def get_entry(self, entry_id: int) -> dict[str, Any]:
        """Return one entry or fail like the reader on an unknown id."""
        self._check("get_entry", entry_id)
        if entry_id not in self.entries:
            raise MinifluxAPIError("not found", status_code=404)
        return dict(self.entries[entry_id])

    async def update_entries_status(self, entry_ids: list[int], status: str) -> bool:
        """Set the status of the given entries."""
        self._check("update_entries_status", (entry_ids, status))
        for entry_id in entry_ids:
            self.entries[entry_id]["status"] = status
        return True

    async def toggle_bookmark(self, entry_id: int) -> bool:
        """Flip the star of one entry."""
        self._check("toggle_bookmark", entry_id)
        self.entries[entry_id]["starred"] = not self.entries[entry_id]["starred"]
        return True

    async def mark_feed_read(self, feed_id: int) -> None:
        """Mark every entry of one feed as read."""
        self._check("mark_feed_read", feed_id)

    async def mark_category_read(self, category_id: int) -> None:
        """Mark every entry of one category as read."""
        self._check("mark_category_read", category_id)

    async def mark_user_read(self, user_id: int) -> None:
        """Mark every entry of the user as read."""
        self._check("mark_user_read", user_id)

    async def current_user(self) -> dict[str, Any]:
        """Return the token's user."""
        self._check("current_user", None)
        return {"id": 7}

    async def list_feeds(self) -> list[dict[str, Any]]:
        """Return the configured feeds."""
        self._check("list_feeds", None)
        return list(self.feeds.values())

    async def list_categories(self) -> list[dict[str, Any]]:
        """Return one category per distinct feed category."""
        self._check("list_categories", None)
        return [{"id": 1, "title": "Tecnología"}]

    async def refresh_feed(self, feed_id: int) -> bool:
        """Accept a refresh request."""
        self._check("refresh_feed", feed_id)
        return True

    async def update_feed(self, feed_id: int, **fields: Any) -> dict[str, Any]:
        """Apply the given fields to one feed."""
        self._check("update_feed", (feed_id, fields))
        self.feeds[feed_id].update({key: value for key, value in fields.items() if value is not None})
        return dict(self.feeds[feed_id])

    async def delete_feed(self, feed_id: int) -> bool:
        """Remove one feed."""
        self._check("delete_feed", feed_id)
        self.feeds.pop(feed_id, None)
        return True


class RecordingIntake:
    """Intake double that records the candidates and reports them as added."""

    def __init__(self) -> None:
        self.batches: list[list[Any]] = []

    async def add(self, candidates: list[Any]) -> dict[str, Any]:
        """Report every candidate as added."""
        self.batches.append(candidates)
        rows = [{"url": candidate.url, "added": True, "verdict": "alive", "reason": None} for candidate in candidates]
        return {"summary": {"received": len(rows), "added": len(rows), "rejected": 0}, "feeds": rows}
