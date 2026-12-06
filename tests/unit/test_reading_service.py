"""Reading service, reader adapter, and entry API for the single frontend (#66)."""

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from tests.reading_fixtures import ReadingReader, raw_entry, raw_feed
from tests.unit.test_ui_design import session  # noqa: F401

from app.adapters.miniflux.client import MinifluxClient
from app.main import app
from app.routers import entries as entries_route
from app.services.reading import mark_all_read, safe_content, set_starred

client = TestClient(app)


async def test_starring_toggles_only_when_the_state_changes() -> None:
    """Setting the current state is a no-op; setting the other one toggles once."""
    reader = ReadingReader([raw_entry(1, starred=True)])

    assert await set_starred(reader, 1, True) is True
    assert "toggle_bookmark" not in reader.names()

    assert await set_starred(reader, 1, False) is False
    assert reader.names().count("toggle_bookmark") == 1


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ({"feed_id": 3}, ("mark_feed_read", 3)),
        ({"category_id": 4}, ("mark_category_read", 4)),
        ({}, ("mark_user_read", 7)),
    ],
)
async def test_mark_all_read_uses_the_narrowest_scope(scope: dict[str, int], expected: tuple[str, int]) -> None:
    """A feed wins over a category; no scope marks the whole account."""
    reader = ReadingReader()

    await mark_all_read(reader, **scope)

    assert expected in reader.calls


@pytest.mark.parametrize(
    "dangerous",
    [
        "<script>alert(1)</script>",
        '<img src="x" onerror="alert(1)">',
        '<a href="javascript:alert(1)">x</a>',
        '<iframe src="https://evil.test"></iframe>',
    ],
)
def test_content_is_sanitized_before_rendering(dangerous: str) -> None:
    """Scripts, event handlers, javascript: URLs and frames never survive."""
    cleaned = safe_content(f"<p>Texto</p>{dangerous}")

    assert "<p>Texto</p>" in cleaned
    for marker in ("<script", "onerror", "javascript:", "<iframe"):
        assert marker not in cleaned


def test_links_open_safely_and_empty_content_is_empty() -> None:
    """Kept links carry a safe rel, and missing content renders nothing."""
    assert 'rel="noopener noreferrer nofollow"' in safe_content('<a href="https://ok.test">ok</a>')
    assert safe_content(None) == ""


async def test_the_adapter_calls_the_reader_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    """Star toggle and the three mark-all scopes map to the documented paths."""
    calls: list[tuple[str, str]] = []
    adapter = MinifluxClient()

    async def fake_request(method: str, path: str, **kwargs: Any) -> httpx.Response:
        calls.append((method, path))
        return httpx.Response(204, request=httpx.Request(method, "http://miniflux.test"))

    monkeypatch.setattr(adapter, "_request", fake_request)

    assert await adapter.toggle_bookmark(5) is True
    await adapter.mark_feed_read(3)
    await adapter.mark_category_read(4)
    await adapter.mark_user_read(7)

    assert calls == [
        ("PUT", "/v1/entries/5/bookmark"),
        ("PUT", "/v1/feeds/3/mark-all-as-read"),
        ("PUT", "/v1/categories/4/mark-all-as-read"),
        ("PUT", "/v1/users/7/mark-all-as-read"),
    ]


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> ReadingReader:
    """Serve the entry API from the in-memory reader."""
    double = ReadingReader([raw_entry(1), raw_entry(2, status="read", starred=True)])
    monkeypatch.setattr(entries_route, "_client", lambda: double)
    return double


def test_patch_sets_the_star_and_the_status(reader: ReadingReader) -> None:
    """Both fields are accepted alone or together."""
    starred = client.patch("/api/v1/entries/1", json={"starred": True})
    both = client.patch("/api/v1/entries/1", json={"status": "read", "starred": False})

    assert starred.status_code == 200 and starred.json()["data"]["starred"] is True
    assert both.json()["data"] == {"entry_id": 1, "status": "read", "updated": True, "starred": False}
    assert reader.entries[1]["status"] == "read" and reader.entries[1]["starred"] is False


def test_patch_without_a_field_is_rejected(reader: ReadingReader) -> None:
    """An empty change answers 422 with the documented envelope."""
    response = client.patch("/api/v1/entries/1", json={})

    assert response.status_code == 422
    assert response.json()["detail"]["error"]["code"] == "ENTRY_UPDATE_EMPTY"


def test_mark_all_read_route_reports_its_scope(reader: ReadingReader) -> None:
    """The route marks the requested scope and says which one it used."""
    response = client.post("/api/v1/entries/mark-all-read", json={"feed_id": 3})

    assert response.status_code == 200
    assert response.json()["data"] == {"scope": "feed", "id": 3}
    assert ("mark_feed_read", 3) in reader.calls


async def test_a_folder_selection_also_asks_each_feed_for_the_newest(session: Session) -> None:  # noqa: F811
    """Each feed of the folder is read newest first before the merge."""
    from app.services.feed_folders import FeedFolderStore
    from app.services.reading import EntryQuery, entries_page

    store = FeedFolderStore(session)
    store.record("https://alpha.test/rss", ["IA"])
    reader = ReadingReader([raw_entry(1)], [raw_feed(1, feed_url="https://alpha.test/rss")])

    await entries_page(reader, store, EntryQuery(folders=["IA"], newest_first=True), limit=10, offset=0)

    sent = next(argument for name, argument in reader.calls if name == "get_entries_page")
    assert sent["order"] == "published_at" and sent["direction"] == "desc"
