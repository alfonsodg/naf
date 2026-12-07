"""Background tasks for report generation and audio synthesis (#67).

A request records a task and returns at once; the work runs after the response
in the same process, with its own session. The task row is what a page or a
client follows, and a restart turns every unfinished task into a failed one so
the user can retry it. Messages stored on a task are Spanish and never carry
the provider's raw answer.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import CitationValidationError, MinifluxAPIError, ReportGenerationError, TTSError
from app.core.logging import get_logger
from app.core.ports.feed_reader import FeedReader
from app.core.ports.report_generator import ReportGenerator
from app.core.ports.storage import AudioStorage
from app.core.ports.tts import TTSProvider
from app.models import BackgroundTask
from app.schemas.reports import ReportCreateRequest
from app.services.audio import AudioService
from app.services.mp3 import mp3_for
from app.services.reporting import ReportService

logger = get_logger(__name__)

ACTIVE = ("queued", "running")
READER_FAILED = "No se pudo consultar el lector de fuentes. Comprueba que el motor de lectura esté disponible."
CITATIONS_FAILED = "El informe generado no tiene una fuente válida para cada afirmación. No se ha publicado."
GENERATION_FAILED = "No se pudo generar el informe. Inténtalo de nuevo más tarde."
AUDIO_FAILED = "No se pudo generar el audio. El informe de texto sigue disponible y puedes volver a intentarlo."
INTERRUPTED = "La tarea se interrumpió por un reinicio del servicio; vuelve a intentarlo."


@dataclass(frozen=True)
class TaskDeps:
    """What a background run needs; factories are resolved when the task runs."""

    session_factory: Callable[[], Session]
    settings: Settings
    reader: Callable[[], FeedReader] | None = None
    generator: Callable[[], ReportGenerator] | None = None
    tts: Callable[[], TTSProvider] | None = None
    storage: Callable[[], AudioStorage] | None = None


class TaskStore:
    """Create, read, and move background tasks through their states."""

    def __init__(self, session: Session) -> None:
        """Bind the store to one session."""
        self.session = session

    def create(self, kind: str, report_id: int | None = None) -> BackgroundTask:
        """Record a queued task and return it with its identifier."""
        task = BackgroundTask(kind=kind, status="queued", report_id=report_id)
        self.session.add(task)
        self.session.commit()
        return task

    def get(self, task_id: int) -> BackgroundTask | None:
        """Return one task, or None for an unknown identifier."""
        return self.session.get(BackgroundTask, task_id)

    def active_audio(self, report_id: int) -> BackgroundTask | None:
        """Return the audio task still queued or running for an edition, if any."""
        statement = select(BackgroundTask).where(
            BackgroundTask.kind == "audio",
            BackgroundTask.report_id == report_id,
            BackgroundTask.status.in_(ACTIVE),
        )
        return self.session.execute(statement.limit(1)).scalars().first()

    def mark_running(self, task_id: int) -> None:
        """Move a task to running."""
        self._set(task_id, status="running")

    def finish(self, task_id: int, report_id: int | None = None) -> None:
        """Move a task to done, keeping the edition it produced or voiced."""
        fields: dict[str, Any] = {"status": "done"}
        if report_id is not None:
            fields["report_id"] = report_id
        self._set(task_id, **fields)

    def finish_part(self, task_id: int, report_id: int) -> None:
        """Keep the edition a multi-step task produced while it goes on running."""
        self._set(task_id, report_id=report_id)

    def fail(self, task_id: int, message: str) -> None:
        """Move a task to failed with a message safe to show."""
        self._set(task_id, status="failed", error=message)

    def _set(self, task_id: int, **fields: Any) -> None:
        """Apply the fields to one task and commit."""
        task = self.get(task_id)
        if task is None:
            return
        for name, value in fields.items():
            setattr(task, name, value)
        task.updated_at = datetime.now(UTC).replace(tzinfo=None)  # type: ignore[assignment]
        self.session.commit()


def recover_interrupted(session: Session) -> int:
    """Fail every task a restart left queued or running and return how many."""
    result = session.execute(
        update(BackgroundTask)
        .where(BackgroundTask.status.in_(ACTIVE))
        .values(status="failed", error=INTERRUPTED, updated_at=datetime.now(UTC).replace(tzinfo=None))
    )
    session.commit()
    return int(cast(Any, result).rowcount or 0)


def task_view(task: BackgroundTask) -> dict[str, Any]:
    """Project a task as the API serves it."""
    return {
        "task_id": task.id,
        "kind": task.kind,
        "status": task.status,
        "report_id": task.report_id,
        "error": task.error,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


async def _generate(session: Session, payload: ReportCreateRequest, deps: TaskDeps) -> tuple[int | None, str | None]:
    """Generate one report; return its id, or the Spanish reason it failed."""
    try:
        if deps.reader is None or deps.generator is None:
            raise ReportGenerationError("the report task has no reader or generator")
        report = await ReportService(session, deps.reader(), deps.generator(), deps.settings).create(payload)
        return cast(int, report.id), None
    except MinifluxAPIError:
        return None, READER_FAILED
    except CitationValidationError:
        return None, CITATIONS_FAILED
    except (ReportGenerationError, ImportError):
        return None, GENERATION_FAILED
    except Exception:  # the task must always end; the detail goes to the log only
        logger.exception("report generation failed unexpectedly")
        return None, GENERATION_FAILED


async def _synthesize(session: Session, report_id: int, force: bool, deps: TaskDeps) -> str | None:
    """Synthesize one edition (and its MP3 when Alexa is on); return the Spanish reason it failed."""
    try:
        digest = ReportService.get_report(session, report_id)
        if digest is None or deps.tts is None or deps.storage is None:
            raise TTSError("the audio task has no edition, engine, or storage")
        storage = deps.storage()
        asset = await AudioService(session, deps.tts(), storage, deps.settings).generate(digest, force=force)
    except (TTSError, ImportError):
        return AUDIO_FAILED
    except Exception:  # the task must always end; the detail goes to the log only
        logger.exception("audio synthesis failed unexpectedly")
        return AUDIO_FAILED
    if deps.settings.alexa_skill_id:
        try:
            await mp3_for(
                storage, str(asset.file_path), str(asset.filename), report_id, deps.settings.alexa_mp3_bitrate_kbps
            )
        except Exception:  # the WAV is the edition; a missing MP3 is encoded again on demand
            logger.warning("could not prepare the MP3 of report %s", report_id, exc_info=True)
    return None


async def run_report_task(task_id: int, payload: ReportCreateRequest, deps: TaskDeps) -> None:
    """Generate one report for a task and record how it ended."""
    session = deps.session_factory()
    store = TaskStore(session)
    try:
        store.mark_running(task_id)
        report_id, failure = await _generate(session, payload, deps)
        if failure is None:
            store.finish(task_id, report_id=report_id)
        else:
            store.fail(task_id, failure)
    finally:
        session.close()


async def run_audio_task(task_id: int, report_id: int, force: bool, deps: TaskDeps) -> None:
    """Synthesize the spoken edition for a task and record how it ended."""
    session = deps.session_factory()
    store = TaskStore(session)
    try:
        store.mark_running(task_id)
        failure = await _synthesize(session, report_id, force, deps)
        if failure is None:
            store.finish(task_id, report_id=report_id)
        else:
            store.fail(task_id, failure)
    finally:
        session.close()


async def run_report_audio_task(task_id: int, payload: ReportCreateRequest, deps: TaskDeps) -> None:
    """Generate a report and then its audio as one task, as a voice request needs (#69)."""
    session = deps.session_factory()
    store = TaskStore(session)
    try:
        store.mark_running(task_id)
        report_id, failure = await _generate(session, payload, deps)
        if failure is None and report_id is not None:
            store.finish_part(task_id, report_id)
            failure = await _synthesize(session, report_id, False, deps)
        if failure is None:
            store.finish(task_id, report_id=report_id)
        else:
            store.fail(task_id, failure)
    finally:
        session.close()
