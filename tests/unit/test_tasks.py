"""Report and audio generation as background tasks (#67).

The test client runs background tasks before it returns, so each test sees
the finished task right after the request that started it.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.ui_fixtures import FakeGenerator, FakeReader, FakeStorage, FakeTTS, entry, make_report, report_form, settings

from app.core.exceptions import ReportGenerationError, TTSError
from app.db.base import Base
from app.db.session import get_session
from app.main import app
from app.models import BackgroundTask, Digest
from app.routers import reports, tasks, ui
from app.services.tasks import TaskStore, recover_interrupted

client = TestClient(app, follow_redirects=False)


@pytest.fixture
def session() -> Iterator[Session]:
    """Yield a session bound to a fresh in-memory database, served by the app."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    opened = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    app.dependency_overrides[get_session] = lambda: opened
    try:
        yield opened
    finally:
        app.dependency_overrides.clear()
        opened.close()
        engine.dispose()


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[FakeGenerator, FakeTTS]]:
    """Replace the reader, generator, speech engine, storage, and settings of both routers."""

    def _wire(generator: FakeGenerator | None = None, tts: FakeTTS | None = None) -> tuple[FakeGenerator, FakeTTS]:
        generator = generator or FakeGenerator()
        tts = tts or FakeTTS()
        reader = FakeReader([entry(7, "2026-11-23T09:00:00Z")])
        for module in (ui, reports):
            monkeypatch.setattr(module, "_reader", lambda: reader)
            monkeypatch.setattr(module, "_generator", lambda: generator)
            monkeypatch.setattr(module, "_tts", lambda: tts)
            monkeypatch.setattr(module, "_audio_storage", lambda: FakeStorage())
            monkeypatch.setattr(module, "app_settings", settings(task_refresh_seconds=4))
        monkeypatch.setattr(tasks, "app_settings", settings(task_refresh_seconds=4))
        return generator, tts

    return _wire


def _task(session: Session) -> BackgroundTask:
    """Return the only stored task."""
    session.expire_all()
    return session.execute(select(BackgroundTask)).scalars().one()


def test_the_form_starts_a_task_that_ends_on_the_report(session: Session, wire: Callable[..., Any]) -> None:
    """The form answers at once with the task page, which leads to the edition."""
    wire()

    started = client.post("/ui/reports", data=report_form())
    task = _task(session)
    done = client.get(started.headers["location"])

    assert started.status_code == 303 and started.headers["location"] == f"/tasks/{task.id}"
    assert task.kind == "report" and task.status == "done"
    report = session.execute(select(Digest)).scalars().one()
    assert done.status_code == 303 and done.headers["location"] == f"/reports/{report.id}"


def test_a_failed_generation_is_explained_without_the_provider_detail(
    session: Session, wire: Callable[..., Any]
) -> None:
    """The task page states the failure in English and keeps the secret out."""
    generator = FakeGenerator()
    generator.error = ReportGenerationError("provider rejected key sk-secret")
    wire(generator=generator)

    started = client.post("/ui/reports", data=report_form())
    page = client.get(started.headers["location"])

    assert _task(session).status == "failed"
    assert page.status_code == 200
    assert "The report could not be generated" in page.text and "sk-secret" not in page.text
    assert 'href="/"' in page.text


def test_the_audio_runs_as_a_task_and_returns_with_a_notice(session: Session, wire: Callable[..., Any]) -> None:
    """The audio button starts a task that ends on the edition with its notice."""
    wire()
    digest = make_report(session)

    started = client.post(f"/ui/reports/{digest.id}/audio")
    task = _task(session)
    done = client.get(started.headers["location"])

    assert started.headers["location"] == f"/tasks/{task.id}"
    assert task.kind == "audio" and task.status == "done" and task.report_id == digest.id
    assert done.headers["location"] == f"/reports/{digest.id}?notice=audio"
    session.refresh(digest)
    assert digest.has_audio is True


def test_a_second_click_joins_the_running_synthesis(session: Session, wire: Callable[..., Any]) -> None:
    """While an audio task is active for an edition, no other one starts."""
    _, tts = wire()
    digest = make_report(session)
    store = TaskStore(session)
    running = store.create("audio", report_id=digest.id)
    store.mark_running(running.id)

    response = client.post(f"/ui/reports/{digest.id}/audio")

    assert response.headers["location"] == f"/tasks/{running.id}"
    assert tts.calls == []
    assert session.execute(select(BackgroundTask)).scalars().all() == [running]


def test_a_running_task_page_refreshes_itself(session: Session, wire: Callable[..., Any]) -> None:
    """The waiting page reloads on the configured cadence and says what it waits for."""
    wire()
    digest = make_report(session)
    store = TaskStore(session)
    running = store.create("audio", report_id=digest.id)
    store.mark_running(running.id)

    page = client.get(f"/tasks/{running.id}")

    assert page.status_code == 200
    assert '<meta http-equiv="refresh" content="4">' in page.text
    assert "Generating the audio" in page.text


def test_a_failed_audio_keeps_the_text_and_offers_a_retry(session: Session, wire: Callable[..., Any]) -> None:
    """A speech failure ends the task as failed and links back to the edition."""
    tts = FakeTTS()
    tts.error = TTSError("engine failed")
    wire(tts=tts)
    digest = make_report(session)

    page = client.get(client.post(f"/ui/reports/{digest.id}/audio").headers["location"])

    assert _task(session).status == "failed"
    assert "The audio could not be generated" in page.text
    assert f'href="/reports/{digest.id}"' in page.text


def test_a_restart_fails_the_unfinished_tasks(session: Session) -> None:
    """Queued and running tasks left by a restart become failed and retryable."""
    store = TaskStore(session)
    queued = store.create("report")
    running = store.create("audio", report_id=1)
    store.mark_running(running.id)
    finished = store.create("report")
    store.finish(finished.id, report_id=1)

    assert recover_interrupted(session) == 2

    session.expire_all()
    assert store.get(queued.id).status == "failed" and store.get(running.id).status == "failed"
    assert "restart" in (store.get(running.id).error or "")
    assert store.get(finished.id).status == "done"


def test_the_api_answers_202_when_asked_to_respond_async(session: Session, wire: Callable[..., Any]) -> None:
    """`Prefer: respond-async` returns the task; the task endpoint reports the result."""
    wire()

    started = client.post("/api/v1/reports", json={}, headers={"Prefer": "respond-async"})
    task_id = started.json()["data"]["task_id"]
    state = client.get(f"/api/v1/tasks/{task_id}").json()["data"]

    assert started.status_code == 202 and started.headers["location"] == f"/api/v1/tasks/{task_id}"
    assert state["status"] == "done" and state["kind"] == "report" and state["report_id"] is not None


def test_the_api_audio_can_also_run_as_a_task(session: Session, wire: Callable[..., Any]) -> None:
    """The audio route honours the same preference and reports the edition it voiced."""
    wire()
    digest = make_report(session)

    started = client.post(f"/api/v1/reports/{digest.id}/audio", headers={"Prefer": "respond-async"})
    state = client.get(f"/api/v1/tasks/{started.json()['data']['task_id']}").json()["data"]

    assert started.status_code == 202
    assert state == {**state, "kind": "audio", "status": "done", "report_id": digest.id}


def test_an_unknown_task_answers_404(session: Session) -> None:
    """Both the page and the API use their not-found answers."""
    assert client.get("/tasks/999").status_code == 404
    assert client.get("/api/v1/tasks/999").status_code == 404


def test_the_report_page_points_to_the_running_audio(session: Session, wire: Callable[..., Any]) -> None:
    """While the audio is being made, the edition links to its task instead of offering a new one."""
    wire()
    digest = make_report(session)
    running = TaskStore(session).create("audio", report_id=digest.id)

    page = client.get(f"/reports/{digest.id}").text

    assert "Generating the audio of this report" in page
    assert f'href="/tasks/{running.id}"' in page
    assert "Generar audio" not in page
