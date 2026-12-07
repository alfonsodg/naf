"""Alexa endpoint and the signed MP3 it streams (#69).

Both paths are public at the proxy, because Alexa can send neither the Basic
auth credentials nor a cookie. ``POST /alexa`` therefore proves every request
came from Alexa (signature, certificate, timestamp), checks the skill and the
user, and only then answers. ``GET /alexa/audio/{id}.mp3`` accepts only a link
the skill signed, until it expires.
"""

import json
import re
from datetime import UTC, datetime
from importlib import import_module
from typing import Annotated, Any, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.alexa.verifier import AlexaRequestVerifier
from app.adapters.miniflux.client import MinifluxClient
from app.adapters.storage.local import LocalAudioStorage
from app.core.config import settings as app_settings
from app.core.exceptions import AlexaVerificationError, ReportGenerationError, TTSError
from app.core.logging import get_logger
from app.core.ports.feed_reader import FeedReader
from app.core.ports.report_generator import ReportGenerator
from app.core.ports.storage import AudioStorage
from app.core.ports.tts import TTSProvider
from app.db.session import get_session, get_session_factory
from app.schemas.errors import error_body
from app.schemas.reports import ReportCreateRequest
from app.services.alexa_skill import AlexaSkill
from app.services.audio import AudioService
from app.services.audio_links import audio_link_valid
from app.services.mp3 import mp3_for
from app.services.tasks import TaskDeps, TaskStore, run_audio_task, run_report_audio_task

router = APIRouter()
logger = get_logger(__name__)
SessionDep = Annotated[Session, Depends(get_session)]
FactoryDep = Annotated[sessionmaker[Session], Depends(get_session_factory)]
RANGE = re.compile(r"bytes=(\d*)-(\d*)$")
_VERIFIER = AlexaRequestVerifier()


def _verifier() -> AlexaRequestVerifier:
    """Return the shared verifier, which caches downloaded certificate chains."""
    return _VERIFIER


def _now() -> datetime:
    """Current instant; replaced in tests."""
    return datetime.now(UTC)


def _reader() -> FeedReader:
    """Build the reader adapter."""
    return MinifluxClient()


def _generator() -> ReportGenerator:
    """Resolve the configured report generator."""
    try:
        module = import_module("app.adapters.llm.openai_report")
    except ImportError as exc:
        raise ReportGenerationError("no report generator adapter is installed") from exc
    return cast(ReportGenerator, cast(Any, module).OpenAIReportGenerator(app_settings))


def _tts() -> TTSProvider:
    """Resolve the configured speech engine."""
    try:
        module = import_module("app.adapters.tts.kokoro")
    except ImportError as exc:
        raise TTSError("no speech adapter is installed") from exc
    return cast(TTSProvider, cast(Any, module).KokoroTTS(app_settings))


def _audio_storage() -> AudioStorage:
    """Build the local audio storage adapter."""
    return cast(AudioStorage, LocalAudioStorage())


def _refuse(status: int, code: str, message: str) -> HTTPException:
    """Build an error in the documented envelope."""
    return HTTPException(status_code=status, detail=error_body(code, message))


def _check_caller(body: dict[str, Any]) -> None:
    """Serve only the configured skill and, when listed, the allowed users."""
    system = (body.get("context") or {}).get("System") or body.get("session") or {}
    skill = str((system.get("application") or {}).get("applicationId", ""))
    user = str((system.get("user") or {}).get("userId", ""))
    if skill != app_settings.alexa_skill_id:
        raise _refuse(403, "ALEXA_SKILL_UNKNOWN", "the request is for another skill")
    allowed = {value.strip() for value in app_settings.alexa_user_ids.split(",") if value.strip()}
    logger.info("alexa request from user %s", user)
    if allowed and user not in allowed:
        raise _refuse(403, "ALEXA_USER_UNKNOWN", "the user is not allowed to use this skill")


@router.post("/alexa")
async def alexa(
    request: Request, session: SessionDep, factory: FactoryDep, background: BackgroundTasks
) -> JSONResponse:
    """Verify one Alexa request and answer it."""
    if not (app_settings.alexa_skill_id and app_settings.alexa_audio_secret and app_settings.public_url):
        raise _refuse(503, "ALEXA_NOT_CONFIGURED", "the Alexa skill is not configured")
    raw = await request.body()
    try:
        body = json.loads(raw)
        verifier = _verifier()
        await verifier.verify(
            request.headers.get("SignatureCertChainUrl", ""), request.headers.get("Signature-256", ""), raw
        )
        verifier.verify_timestamp(str((body.get("request") or {}).get("timestamp", "")))
    except (AlexaVerificationError, ValueError, AttributeError) as exc:
        logger.warning("rejected an Alexa request: %s", exc)
        raise _refuse(400, "ALEXA_REQUEST_INVALID", "the request could not be verified") from exc
    _check_caller(body)
    store = TaskStore(session)
    audio_deps = TaskDeps(session_factory=factory, settings=app_settings, tts=_tts, storage=_audio_storage)

    def start_audio(report_id: int) -> None:
        if store.active_audio(report_id) is None:
            task = store.create("audio", report_id=report_id)
            background.add_task(run_audio_task, cast(int, task.id), report_id, False, audio_deps)

    def start_report() -> None:
        task = store.create("report_audio")
        deps = TaskDeps(
            session_factory=factory,
            settings=app_settings,
            reader=_reader,
            generator=_generator,
            tts=_tts,
            storage=_audio_storage,
        )
        background.add_task(run_report_audio_task, cast(int, task.id), ReportCreateRequest(since_last=True), deps)

    answer = AlexaSkill(session, app_settings, _now(), start_audio, start_report).handle(body)
    return JSONResponse(answer)


@router.get("/alexa/audio/{report_id}.mp3", response_model=None)
async def alexa_audio(
    report_id: int,
    request: Request,
    session: SessionDep,
    exp: Annotated[int, Query()] = 0,
    sig: Annotated[str, Query(max_length=128)] = "",
) -> Response:
    """Serve the MP3 of an edition for a valid signed link, honouring a byte range."""
    if not audio_link_valid(report_id, exp, sig, app_settings.alexa_audio_secret, _now()):
        raise _refuse(403, "AUDIO_LINK_INVALID", "the audio link is invalid or expired")
    asset = AudioService.latest_asset(session, report_id)
    if asset is None:
        raise _refuse(404, "AUDIO_NOT_FOUND", "the edition has no audio")
    try:
        data = await mp3_for(
            _audio_storage(), str(asset.file_path), str(asset.filename), report_id, app_settings.alexa_mp3_bitrate_kbps
        )
    except (KeyError, FileNotFoundError, OSError, ValueError) as exc:
        raise _refuse(404, "AUDIO_NOT_FOUND", "the stored audio could not be read") from exc
    return _ranged(data, request.headers.get("range"))


def _ranged(data: bytes, header: str | None) -> Response:
    """Answer the whole file, or the single byte range a player asked for."""
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    match = RANGE.match((header or "").strip())
    if not match or not any(match.groups()):
        return Response(data, media_type="audio/mpeg", headers=headers)
    first, last = match.groups()
    size = len(data)
    start = int(first) if first else max(0, size - int(last))
    end = min(int(last), size - 1) if first and last else size - 1
    if start >= size or start > end:
        return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return Response(data[start : end + 1], status_code=206, media_type="audio/mpeg", headers=headers)
