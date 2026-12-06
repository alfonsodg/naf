"""The reader carries the NAF design and both interfaces link each other (#65)."""

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from tests.unit.test_ui_design import session  # noqa: F401

from app.adapters.miniflux.client import MinifluxClient
from app.core.config import Settings
from app.core.exceptions import MinifluxAPIError
from app.main import app
from app.routers import reader_theme as route
from app.routers import ui_support
from app.services.reader_theme import READER_THEME, apply_reader_theme, build_script, build_stylesheet

STATIC = Path(__file__).resolve().parents[2] / "src" / "app" / "static"
client = TestClient(app)


def _settings(**overrides: Any) -> Settings:
    """Build settings with the deployment values a test does not care about."""
    base: dict[str, Any] = {
        "database_url": "postgresql://test:test@localhost:5432/naf_test",
        "miniflux_url": "http://localhost:8080",
        "miniflux_api_key": "test-token",
        **overrides,
    }
    return Settings(**base)


class _Reader:
    """Reader double that records the user update."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.updates: list[tuple[int, dict[str, Any]]] = []

    async def current_user(self) -> dict[str, Any]:
        """Return the token's user, or fail like an unreachable reader."""
        if self.error is not None:
            raise self.error
        return {"id": 7, "username": "admin"}

    async def update_user(self, user_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        """Record the fields sent for one user."""
        self.updates.append((user_id, fields))
        return {"id": user_id, **fields}


def test_the_stylesheet_reuses_the_tokens_and_maps_the_reader_variables() -> None:
    """One color source: the NAF tokens come first, then the reader mapping."""
    css = build_stylesheet()
    tokens = (STATIC / "tokens.css").read_text(encoding="utf-8")

    assert css.startswith(tokens.strip())
    assert "--body-background: var(--bg)" in css
    assert "--button-primary-background: var(--accent)" in css
    assert "http://" not in css and "https://" not in css and "@import" not in css


def test_the_reader_mapping_is_a_small_local_file() -> None:
    """The mapping stays under the file limit."""
    assert len((STATIC / "reader.css").read_text(encoding="utf-8").splitlines()) < 300


def test_the_script_links_back_to_naf_with_an_escaped_url() -> None:
    """The back link is built with textContent and a JSON-encoded address."""
    script = build_script("https://naf.example.test/")

    assert json.dumps("https://naf.example.test/") in script
    assert "textContent" in script and "innerHTML" not in script


def test_no_naf_address_means_no_script() -> None:
    """Without a public address the reader gets no link and no script."""
    assert build_script("") == ""


async def test_applying_sends_the_theme_the_stylesheet_and_the_script() -> None:
    """The token's user receives the system theme, the stylesheet, and the link."""
    reader = _Reader()

    applied = await apply_reader_theme(reader, _settings(public_url="https://naf.example.test"))

    user_id, fields = reader.updates[0]
    assert user_id == 7
    assert fields["theme"] == READER_THEME == "system_sans_serif"
    assert fields["stylesheet"] == build_stylesheet()
    assert fields["custom_js"] == build_script("https://naf.example.test")
    assert applied == {"user_id": 7, "theme": READER_THEME, "stylesheet_bytes": len(fields["stylesheet"]), "link": True}


async def test_the_adapter_reads_me_and_updates_the_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """current_user reads /v1/me and update_user sends a PUT with the fields."""
    calls: list[tuple[str, str, Any]] = []
    adapter = MinifluxClient()

    async def fake_request(method: str, path: str, **kwargs: Any) -> httpx.Response:
        calls.append((method, path, kwargs.get("json_body")))
        return httpx.Response(200, json={"id": 7}, request=httpx.Request(method, "http://miniflux.test"))

    monkeypatch.setattr(adapter, "_request", fake_request)

    assert await adapter.current_user() == {"id": 7}
    await adapter.update_user(7, {"theme": "system_sans_serif"})

    assert calls == [("GET", "/v1/me", None), ("PUT", "/v1/users/7", {"theme": "system_sans_serif"})]


def test_the_route_applies_the_theme(monkeypatch: pytest.MonkeyPatch) -> None:
    """PUT applies the design and reports what it sent; a second call is the same."""
    reader = _Reader()
    monkeypatch.setattr(route, "_client", lambda: reader)
    monkeypatch.setattr(route, "app_settings", _settings())

    first = client.put("/api/v1/reader/theme")
    second = client.put("/api/v1/reader/theme")

    assert first.status_code == 200
    assert first.json() == second.json()
    assert first.json()["data"]["link"] is False
    assert reader.updates[0] == reader.updates[1]


def test_an_unreachable_reader_answers_502(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader failure uses the documented error envelope."""
    monkeypatch.setattr(route, "_client", lambda: _Reader(MinifluxAPIError("down")))
    monkeypatch.setattr(route, "app_settings", _settings())

    response = client.put("/api/v1/reader/theme")

    assert response.status_code == 502
    assert response.json()["detail"]["error"]["code"] == "MINIFLUX_UNAVAILABLE"


@pytest.mark.parametrize(("address", "shown"), [("https://reader.example.test", True), ("", False)])
def test_the_navigation_links_the_reader_only_when_configured(
    session: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    address: str,
    shown: bool,
) -> None:
    """The "Lector" item appears with the configured reader address."""
    monkeypatch.setattr(ui_support, "app_settings", _settings(reader_public_url=address))

    body = client.get("/").text

    assert ('href="https://reader.example.test"' in body) is shown
    assert (">Lector<" in body) is shown


def test_the_reader_mapping_declares_no_color_of_its_own() -> None:
    """Every color comes from tokens.css, so both interfaces change together."""
    mapping = (STATIC / "reader.css").read_text(encoding="utf-8")

    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", mapping)


@pytest.mark.parametrize(
    "selector",
    [".item-meta a", ".item-meta-icons li :is(a, button)", ".entry-meta", ".entry-website a"],
)
def test_the_fixed_reader_grays_are_replaced_by_tokens(selector: str) -> None:
    """Miniflux hard-codes #777 and #666 on these; on a NAF surface they miss 4.5:1."""
    mapping = (STATIC / "reader.css").read_text(encoding="utf-8")
    rule = re.search(re.escape(selector) + r"[^{]*\{([^}]*)\}", mapping)

    assert rule is not None
    assert "color: var(--muted)" in rule.group(1)
