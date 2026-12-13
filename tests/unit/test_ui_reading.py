"""Reading list and entry pages of the single frontend (#66)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from tests.reading_fixtures import ReadingReader, raw_entry, settings_with
from tests.unit.test_ui_design import session  # noqa: F401

from app.core.exceptions import MinifluxAPIError
from app.main import app
from app.routers import ui_reading

client = TestClient(app, follow_redirects=False)


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> ReadingReader:
    """Serve the reading pages from the in-memory reader."""
    double = ReadingReader(
        [
            raw_entry(1, title="First news item"),
            raw_entry(2, title="Already read", status="read", starred=True),
            raw_entry(
                3,
                title="Con adjunto",
                content='<p>Hola</p><script>alert(1)</script><img src="x" onerror="alert(1)">',
                enclosures=[{"url": "https://cdn.test/a.mp3", "mime_type": "audio/mpeg", "size": 10}],
            ),
        ]
    )
    monkeypatch.setattr(ui_reading, "_reader", lambda: double)
    monkeypatch.setattr(ui_reading, "app_settings", settings_with())
    return double


def test_the_list_shows_unread_entries_by_default(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Without a status filter only unread entries are asked for and shown."""
    body = client.get("/read").text

    assert reader.calls[0][1]["read"] is False
    assert "First news item" in body and "Already read" not in body
    assert 'href="/read/1"' in body


def test_the_list_forwards_every_filter(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Search, feed, category, starred, and status reach the reader."""
    client.get("/read?search=modelo&feed_id=1&category_id=2&status=all&starred=1&page=2")

    sent = reader.calls[0][1]
    assert sent["search"] == "modelo" and sent["feed_id"] == 1 and sent["category_id"] == 2
    assert sent["read"] is None and sent["starred"] is True
    assert sent["offset"] == ui_reading.app_settings.reading_page_size


def test_an_entry_is_rendered_sanitized_and_marked_read(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Content is cleaned, the enclosure gets a player, and the entry becomes read."""
    body = client.get("/read/3").text

    assert "<p>Hola</p>" in body
    assert "<script>alert" not in body and "onerror" not in body
    assert '<audio controls preload="none" src="https://cdn.test/a.mp3"' in body
    assert reader.entries[3]["status"] == "read"


def test_opening_does_not_mark_read_when_disabled(
    session: Session,  # noqa: F811
    reader: ReadingReader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mark-on-view setting can be turned off."""
    monkeypatch.setattr(ui_reading, "app_settings", settings_with(mark_read_on_view=False))

    client.get("/read/1")

    assert reader.entries[1]["status"] == "unread"


def test_an_unknown_entry_answers_404(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """A missing entry renders the English not-found page."""
    assert client.get("/read/99").status_code == 404


def test_star_and_status_actions_redirect_back(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Each action applies its change and returns to the local page it came from."""
    star = client.post("/ui/entries/1/star", data={"starred": "1", "next": "/read?status=all"})
    status = client.post("/ui/entries/1/status", data={"status": "read", "next": "/read/1"})

    assert star.status_code == 303 and star.headers["location"] == "/read?status=all"
    assert status.headers["location"] == "/read/1"
    assert reader.entries[1]["starred"] is True and reader.entries[1]["status"] == "read"


def test_a_foreign_next_falls_back_to_the_list(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """An absolute or protocol-relative target never leaves NAF."""
    for target in ("https://evil.test/", "//evil.test/", "/sources/../../x"):
        response = client.post("/ui/entries/1/status", data={"status": "unread", "next": target})
        assert response.headers["location"] == "/read"


def test_mark_all_read_keeps_the_scope(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """The current feed scope is marked and the list is shown again."""
    response = client.post("/ui/entries/mark-all-read", data={"feed_id": "1"})

    assert ("mark_feed_read", 1) in reader.calls
    assert response.headers["location"] == "/read?feed_id=1&notice=all-read"


def test_a_reader_failure_renders_a_502(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """The list keeps working as a page when the reader is down."""
    reader.error = MinifluxAPIError("down")

    response = client.get("/read")

    assert response.status_code == 502
    assert "reader" in response.text.lower()


def test_reader_dates_render_from_iso_text() -> None:
    """The reader's ISO text is shown in the display zone; garbage is shown as is."""
    from app.routers.ui_support import format_instant

    assert format_instant("2026-11-23T09:00:00Z", "UTC") == "2026-11-23 09:00 UTC"
    assert format_instant("2026-11-23T09:00:00-05:00", "UTC") == "2026-11-23 14:00 UTC"
    assert format_instant("ayer", "UTC") == "ayer"
    assert format_instant("", "UTC") == "No data"


def test_marking_unread_from_the_entry_returns_to_the_list(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Coming back to the entry would mark it read again, so the unread action goes to the list."""
    body = client.get("/read/2").text
    form = body[body.index('action="/ui/entries/2/status"') :].split("</form>")[0]

    assert 'name="status" value="unread"' in form
    assert 'name="next" value="/read"' in form


def test_the_reading_list_asks_for_the_newest_first(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """The reader's default is insertion order, so the list sends an explicit one."""
    client.get("/read")

    sent = reader.calls[0][1]
    assert sent["order"] == "published_at" and sent["direction"] == "desc"
