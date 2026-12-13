"""Visual design contract of the web pages (#64).

The design is checked where a test can decide it: the color tokens meet the
WCAG AA contrast ratios in both themes, every stylesheet stays under the file
limit and loads nothing from the network, and the pages render the counters,
the colored kinds, and the status symbols with their text labels.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.ui_fixtures import make_report

from app.db.base import Base
from app.db.session import get_session
from app.main import app
from app.routers.ui_theme import report_counts, story_kind

STATIC = Path(__file__).resolve().parents[2] / "src" / "app" / "static"
TEMPLATES = STATIC.parent / "templates"
STYLESHEETS = ("tokens.css", "base.css", "layout.css", "components.css", "pages.css", "reading.css")
KINDS = ("release", "news", "research", "analysis", "other")
TEXT_PAIRS = [
    ("text", "bg"),
    ("text", "surface"),
    ("muted", "surface"),
    ("muted", "bg"),
    ("link", "surface"),
    ("link", "bg"),
    ("on-accent", "accent"),
    ("on-accent", "accent-2"),
    ("header-text", "header-from"),
    ("header-text", "header-to"),
    ("header-text", "hero-end"),
    ("ok-text", "ok-bg"),
    ("warn-text", "warn-bg"),
    ("error-text", "error-bg"),
    *[(f"kind-{kind}-text", f"kind-{kind}-bg") for kind in KINDS],
]
UI_PAIRS = [("focus", "bg"), ("focus", "surface"), *[(f"kind-{kind}", "surface") for kind in KINDS]]

client = TestClient(app)


def _tokens(block: str) -> dict[str, str]:
    """Read the custom properties declared in one CSS block."""
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;", block))


def _themes() -> dict[str, dict[str, str]]:
    """Split tokens.css into the light root block and the dark override."""
    css = (STATIC / "tokens.css").read_text(encoding="utf-8")
    light_block, _, dark_part = css.partition("@media (prefers-color-scheme: dark)")
    light = _tokens(light_block)
    return {"light": light, "dark": {**light, **_tokens(dark_part)}}


def _luminance(color: str) -> float:
    """Relative luminance of a #rrggbb color, as WCAG 2.1 defines it."""
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    """WCAG contrast ratio between two colors."""
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.fixture
def session() -> Iterator[Session]:
    """Yield a session bound to a fresh in-memory database, served by the pages."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    opened = factory()
    app.dependency_overrides[get_session] = lambda: opened
    try:
        yield opened
    finally:
        app.dependency_overrides.clear()
        opened.close()
        engine.dispose()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize(("foreground", "background"), TEXT_PAIRS)
def test_text_tokens_reach_aa_contrast(theme: str, foreground: str, background: str) -> None:
    """Every text and background pair reaches 4.5:1 in both themes."""
    tokens = _themes()[theme]
    assert _contrast(tokens[foreground], tokens[background]) >= 4.5


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize(("foreground", "background"), UI_PAIRS)
def test_control_tokens_reach_ui_contrast(theme: str, foreground: str, background: str) -> None:
    """Focus ring and kind accents reach 3:1 against the surfaces they sit on."""
    tokens = _themes()[theme]
    assert _contrast(tokens[foreground], tokens[background]) >= 3.0


@pytest.mark.parametrize("name", STYLESHEETS)
def test_each_stylesheet_is_small_and_local(name: str) -> None:
    """A stylesheet stays under 300 lines and imports nothing from the network."""
    css = (STATIC / name).read_text(encoding="utf-8")
    assert len(css.splitlines()) < 300
    assert "http://" not in css and "https://" not in css
    assert "@import" not in css


def test_the_layout_links_every_stylesheet_and_no_remote_asset() -> None:
    """The base template loads the local stylesheets in order and nothing remote."""
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    links = re.findall(r'href="/static/([a-z]+\.css)"', base)
    assert tuple(links) == STYLESHEETS
    assert not re.search(r'(src|href)="https?://', base)
    for name in STYLESHEETS:
        assert client.get(f"/static/{name}").status_code == 200


@pytest.mark.parametrize(
    ("pub_type", "kind", "label"),
    [
        ("release", "release", "Lanzamiento"),
        ("announcement", "release", "Anuncio"),
        ("news", "news", "Noticia"),
        ("research", "research", "Research"),
        ("Opinion", "analysis", "Opinion"),
        ("analysis", "analysis", "Analysis"),
        ("podcast", "other", "podcast"),
        (None, "other", "No type"),
    ],
)
def test_a_publication_type_maps_to_a_kind_and_an_english_label(pub_type: str | None, kind: str, label: str) -> None:
    """Known types get a color family and a English label; unknown ones keep their text."""
    assert story_kind(pub_type) == (kind, label)


def test_the_counters_count_the_stored_editions(session: Session) -> None:
    """Total, ready, and with-audio counts come from the stored editions."""
    make_report(session, with_audio=True)
    make_report(session)
    make_report(session, status="no_news")

    assert report_counts(session) == {"total": 3, "ready": 2, "with_audio": 1}


def test_the_home_page_shows_the_counters(session: Session) -> None:
    """The hero block shows each counter beside its label."""
    make_report(session, with_audio=True)

    body = client.get("/").text

    assert 'class="stats"' in body
    assert re.search(r'stat__value">1<.*?stat__label">Reports', body, re.S)
    assert re.search(r'stat__value">1<.*?stat__label">With audio', body, re.S)


def test_a_story_carries_its_kind_color_and_label(session: Session) -> None:
    """The story card names its kind in text and in its class."""
    report = make_report(session)

    body = client.get(f"/reports/{report.id}").text

    assert 'class="story story--news"' in body
    assert 'chip chip--news">News<' in body


def test_a_status_badge_pairs_a_symbol_with_its_label(session: Session) -> None:
    """The status is never shown by color alone."""
    make_report(session)

    body = client.get("/").text

    assert re.search(r'badge badge--ready"><span aria-hidden="true">✓</span>\s*Ready', body)


def test_the_former_single_stylesheet_is_gone() -> None:
    """The split replaced app.css, so no page can load a stale copy."""
    assert not (STATIC / "app.css").exists()
    assert client.get("/static/app.css").status_code == 404


def test_every_page_declares_english(session: Session) -> None:
    """The product is English only, so the shell declares it for screen readers (#72)."""
    assert '<html lang="en">' in client.get("/").text
    assert 'lang="es"' not in (TEMPLATES / "base.html").read_text(encoding="utf-8")
