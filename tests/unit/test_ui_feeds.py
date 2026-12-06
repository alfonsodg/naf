"""Source management from the single frontend (#66)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from tests.reading_fixtures import ReadingReader, RecordingIntake, raw_feed, settings_with
from tests.unit.test_ui_design import session  # noqa: F401

from app.main import app
from app.routers import ui, ui_feeds

client = TestClient(app, follow_redirects=False)
OPML = """<?xml version="1.0"?><opml version="2.0"><body>
<outline text="Tecnología"><outline type="rss" text="Uno" xmlUrl="https://uno.test/rss"/></outline>
</body></opml>"""


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> ReadingReader:
    """Serve the source pages from the in-memory reader."""
    double = ReadingReader(feeds=[raw_feed(1), raw_feed(2, disabled=True)])
    monkeypatch.setattr(ui_feeds, "_reader", lambda: double)
    monkeypatch.setattr(ui, "_reader", lambda: double)
    monkeypatch.setattr(ui_feeds, "app_settings", settings_with())
    return double


@pytest.fixture
def intake(monkeypatch: pytest.MonkeyPatch) -> RecordingIntake:
    """Replace the validating intake with a recording double."""
    double = RecordingIntake()
    monkeypatch.setattr(ui_feeds, "_intake", lambda _session: double)
    return double


def test_the_sources_page_offers_every_action(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Add, import, export, refresh, pause or resume, and delete are reachable."""
    body = client.get("/sources").text

    for marker in (
        'action="/ui/feeds"',
        'action="/ui/feeds/intake"',
        'href="/api/v1/opml/export"',
        'action="/ui/feeds/1/refresh"',
        'action="/ui/feeds/1/pause"',
        'href="/sources/1/delete"',
        ">Reanudar<",
        ">Pausar<",
    ):
        assert marker in body


def test_adding_one_feed_goes_through_the_intake(
    session: Session,  # noqa: F811
    reader: ReadingReader,
    intake: RecordingIntake,
) -> None:
    """A single URL is validated like any other candidate."""
    response = client.post("/ui/feeds", data={"feed_url": "https://nuevo.test/rss", "category": "Ciencia"})

    assert response.headers["location"] == "/sources?notice=added&count=1"
    candidate = intake.batches[0][0]
    assert candidate.url == "https://nuevo.test/rss" and candidate.categories == ("Ciencia",)


def test_a_pasted_list_and_an_opml_file_are_both_imported(
    session: Session,  # noqa: F811
    reader: ReadingReader,
    intake: RecordingIntake,
) -> None:
    """Text lines and an uploaded OPML file become candidates."""
    client.post("/ui/feeds/intake", data={"urls": "https://a.test/rss\nhttps://b.test/rss"})
    client.post("/ui/feeds/intake", files={"opml": ("subs.opml", OPML, "text/xml")})

    assert [candidate.url for candidate in intake.batches[0]] == ["https://a.test/rss", "https://b.test/rss"]
    assert [candidate.url for candidate in intake.batches[1]] == ["https://uno.test/rss"]


def test_an_empty_import_is_refused(session: Session, reader: ReadingReader, intake: RecordingIntake) -> None:  # noqa: F811
    """Nothing to import returns to the page with an error and adds nothing."""
    response = client.post("/ui/feeds/intake", data={"urls": "   "})

    assert response.headers["location"] == "/sources?error=intake-empty"
    assert intake.batches == []


def test_refresh_and_pause_toggle(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Refresh asks the reader; pause flips the disabled flag of that feed."""
    client.post("/ui/feeds/1/refresh")
    paused = client.post("/ui/feeds/1/pause")
    resumed = client.post("/ui/feeds/2/pause")

    assert ("refresh_feed", 1) in reader.calls
    assert paused.headers["location"] == "/sources?notice=paused"
    assert resumed.headers["location"] == "/sources?notice=resumed"
    assert reader.feeds[1]["disabled"] is True and reader.feeds[2]["disabled"] is False


def test_deleting_needs_the_confirmation_page(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """The confirmation warns about the entries; without the confirm field nothing is deleted."""
    page = client.get("/sources/1/delete").text
    refused = client.post("/ui/feeds/1/delete", data={})
    deleted = client.post("/ui/feeds/1/delete", data={"confirm": "1"})

    assert "también se borran todas sus entradas" in page
    assert refused.headers["location"] == "/sources?error=delete-confirm"
    assert deleted.headers["location"] == "/sources?notice=deleted"
    assert reader.names().count("delete_feed") == 1 and 1 not in reader.feeds


def test_the_navigation_is_the_single_frontend(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """Lectura comes first and there is no link to a second interface."""
    body = client.get("/sources").text

    assert 'href="/read"' in body and ">Lectura<" in body
    assert ">Lector<" not in body


def test_the_second_interface_support_is_gone() -> None:
    """The reader theme route and its stylesheet from #65 no longer exist."""
    static = Path(__file__).resolve().parents[2] / "src" / "app" / "static"

    assert client.put("/api/v1/reader/theme").status_code in (404, 405)
    assert not (static / "reader.css").exists()


def test_the_last_check_is_shown_in_the_display_zone(session: Session, reader: ReadingReader) -> None:  # noqa: F811
    """The reader's ISO timestamp is rendered like every other date."""
    body = client.get("/sources").text

    assert "23/11/2026 09:00" in body
    assert "2026-11-23T09:00:00Z" not in body
