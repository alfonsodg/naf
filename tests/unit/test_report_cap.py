"""A capped selection stays continuous for "since the last one" reports (#60)."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from tests.unit.test_reports_api import _entry, _FakeGenerator, _published, _settings, session  # noqa: F401

from app.main import app
from app.routers import reports
from app.services import reporting

client = TestClient(app)
INSTANT = datetime.fromisoformat("2026-11-24T12:00:00+00:00")


class _OrderedReader:
    """Reader double that honors cutoff, order, direction, and limit like the real one."""

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries
        self.calls: list[dict[str, Any]] = []

    async def get_entries_page(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        """Filter by the cutoff, sort as asked, and return one page with the full total."""
        self.calls.append(kwargs)
        after = kwargs.get("published_after")
        selected = [entry for entry in self.entries if after is None or _published(entry) > after]
        selected.sort(key=_published, reverse=kwargs.get("direction") == "desc")
        return selected[: kwargs.get("limit", 100)], len(selected)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _OrderedReader]:
    """Replace the reader, the generator, the settings, and the clock."""

    def _wire(entries: list[dict[str, Any]], **settings: Any) -> _OrderedReader:
        reader = _OrderedReader(entries)
        monkeypatch.setattr(reports, "_reader", lambda: reader)
        monkeypatch.setattr(reports, "_generator", lambda: _FakeGenerator())
        monkeypatch.setattr(reports, "app_settings", _settings(**settings))
        monkeypatch.setattr(reporting, "_now", lambda: INSTANT)
        return reader

    return _wire


def _five() -> list[dict[str, Any]]:
    """Five entries published on consecutive days inside the default window."""
    return [_entry(number, f"2026-11-{20 + number}T09:00:00Z") for number in range(1, 6)]


def _post(payload: dict[str, Any]) -> dict[str, Any]:
    """Create one report and return its stored edition."""
    response = client.post("/api/v1/reports", json=payload)
    assert response.status_code == 201
    data: dict[str, Any] = response.json()["data"]
    return data


def test_the_reader_is_asked_for_an_explicit_order(session: Session, wire: Callable[..., _OrderedReader]) -> None:  # noqa: F811
    """The selection never relies on the reader's default ordering."""
    reader = wire(_five())

    _post({})

    assert reader.calls[0]["order"] == "published_at"
    assert reader.calls[0]["direction"] == "asc"


def test_a_capped_selection_keeps_the_oldest_and_records_what_it_left_out(
    session: Session,  # noqa: F811
    wire: Callable[..., _OrderedReader],
) -> None:
    """The edition says how many entries matched, how many it kept, and how many it left."""
    wire(_five(), report_max_entries=2)

    edition = _post({})

    assert edition["entry_ids"] == [2, 1]
    assert edition["cursor"] == "2026-11-22T09:00:00+00:00"
    assert edition["meta"]["matched_count"] == 5
    assert edition["meta"]["entry_count"] == 2
    assert edition["meta"]["omitted_count"] == 3


def test_since_last_walks_through_the_omitted_entries_without_repeats(
    session: Session,  # noqa: F811
    wire: Callable[..., _OrderedReader],
) -> None:
    """Each incremental report continues exactly where the previous one stopped."""
    wire(_five(), report_max_entries=2)

    first = _post({})
    second = _post({"since_last": True})
    third = _post({"since_last": True})

    assert sorted(first["entry_ids"]) == [1, 2]
    assert sorted(second["entry_ids"]) == [3, 4]
    assert third["entry_ids"] == [5]
    assert third["meta"]["omitted_count"] == 0


def test_an_uncapped_selection_reports_nothing_omitted(session: Session, wire: Callable[..., _OrderedReader]) -> None:  # noqa: F811
    """A selection that fits the cap keeps the newest-first order and omits nothing."""
    wire(_five())

    edition = _post({})

    assert edition["entry_ids"] == [5, 4, 3, 2, 1]
    assert edition["cursor"] == "2026-11-25T09:00:00+00:00"
    assert edition["meta"]["omitted_count"] == 0
