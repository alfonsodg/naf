"""The Alexa skill endpoint and the signed MP3 link (#69)."""

from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.alexa_fixtures import NOW, SKILL_ID, USER_ID, envelope, intent, raw
from tests.ui_fixtures import SEGMENTS, FakeGenerator, FakeReader, FakeStorage, FakeTTS, entry, make_report, settings

from app.core.exceptions import AlexaVerificationError
from app.db.base import Base
from app.db.session import get_session
from app.main import app
from app.models import AudioAsset, BackgroundTask
from app.routers import alexa
from app.services.audio_links import sign_audio_link
from app.services.audio_track import silence, wav_bytes

client = TestClient(app)
SECRET = "test-audio-secret"


class _Verifier:
    """Verifier double: accepts unless told to fail, and records the headers."""

    def __init__(self) -> None:
        self.fail = False
        self.seen: list[tuple[str, str]] = []

    async def verify(self, cert_url: str, signature: str, body: bytes) -> None:
        """Pass or fail like the real verifier."""
        self.seen.append((cert_url, signature))
        if self.fail:
            raise AlexaVerificationError("bad signature")

    def verify_timestamp(self, timestamp: str) -> None:
        """Accept any timestamp; the real check has its own tests."""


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
def wire(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[_Verifier, FakeStorage]]:
    """Wire the endpoint to doubles and to settings for one skill and one user."""

    def _wire(**overrides: Any) -> tuple[_Verifier, FakeStorage]:
        verifier, storage = _Verifier(), FakeStorage()
        base = {
            "alexa_skill_id": SKILL_ID,
            "alexa_user_ids": USER_ID,
            "alexa_audio_secret": SECRET,
            "public_url": "https://naf.example.test",
            **overrides,
        }
        monkeypatch.setattr(alexa, "_verifier", lambda: verifier)
        monkeypatch.setattr(alexa, "_reader", lambda: FakeReader([entry(7, "2026-11-23T09:00:00Z")]))
        monkeypatch.setattr(alexa, "_generator", lambda: FakeGenerator())
        monkeypatch.setattr(alexa, "_tts", lambda: FakeTTS())
        monkeypatch.setattr(alexa, "_audio_storage", lambda: storage)
        monkeypatch.setattr(alexa, "app_settings", settings(**base))
        monkeypatch.setattr(alexa, "_now", lambda: NOW)
        return verifier, storage

    return _wire


def _ask(body: dict[str, Any]) -> dict[str, Any]:
    """Send one signed-looking request and return the response object."""
    response = client.post(
        "/alexa",
        content=raw(body),
        headers={"SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/c.pem", "Signature-256": "c2ln"},
    )
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    assert data["version"] == "1.0"
    return data["response"]


def _voiced(session: Session) -> Any:
    """Store a ready edition with a timed audio asset."""
    digest = make_report(session, with_audio=True)
    asset = session.execute(select(AudioAsset)).scalars().one()
    asset.segments = SEGMENTS
    session.commit()
    return digest


def test_launch_offers_both_options_and_keeps_listening(session: Session, wire: Callable[..., Any]) -> None:
    """The welcome names what can be asked and waits for an answer."""
    wire()

    reply = _ask(envelope({"type": "LaunchRequest"}))

    assert "último informe" in reply["outputSpeech"]["text"] and "nuevo" in reply["outputSpeech"]["text"]
    assert reply["shouldEndSession"] is False and reply["reprompt"]["outputSpeech"]["text"]


def test_the_latest_report_plays_through_a_signed_link(session: Session, wire: Callable[..., Any]) -> None:
    """The newest voiced edition is streamed from a signed HTTPS MP3 link."""
    wire()
    digest = _voiced(session)

    reply = _ask(envelope(intent("UltimoInformeIntent")))

    play = reply["directives"][0]
    stream = play["audioItem"]["stream"]
    link = urlsplit(stream["url"])
    assert play["type"] == "AudioPlayer.Play" and play["playBehavior"] == "REPLACE_ALL"
    assert link.scheme == "https" and link.path == f"/alexa/audio/{digest.id}.mp3"
    assert stream["token"] == f"report-{digest.id}" and stream["offsetInMilliseconds"] == 0
    assert "Radar semanal" in reply["outputSpeech"]["text"] and reply["shouldEndSession"] is True
    query = parse_qs(link.query)
    assert query["sig"] and query["exp"]


def test_a_ready_report_without_audio_starts_its_synthesis(session: Session, wire: Callable[..., Any]) -> None:
    """When the newest edition has no audio, the skill starts it and says so."""
    wire()
    digest = make_report(session)

    reply = _ask(envelope(intent("UltimoInformeIntent")))

    task = session.execute(select(BackgroundTask)).scalars().one()
    assert task.kind == "audio" and task.report_id == digest.id
    assert "preparando" in reply["outputSpeech"]["text"] and "directives" not in reply


def test_no_report_yet_is_said_plainly(session: Session, wire: Callable[..., Any]) -> None:
    """With nothing stored the skill explains how to get the first report."""
    wire()

    reply = _ask(envelope(intent("UltimoInformeIntent")))

    assert "Todavía no hay informes" in reply["outputSpeech"]["text"]


def test_a_new_report_runs_as_one_task_and_gets_its_audio(session: Session, wire: Callable[..., Any]) -> None:
    """The voice request starts a since-last report and its audio after it."""
    wire()

    reply = _ask(envelope(intent("NuevoInformeIntent")))

    session.expire_all()
    task = session.execute(select(BackgroundTask)).scalars().one()
    assert task.kind == "report_audio" and task.status == "done" and task.report_id is not None
    assert session.execute(select(AudioAsset)).scalars().one().digest_id == task.report_id
    assert "informe nuevo" in reply["outputSpeech"]["text"]


def test_pause_stops_and_resume_continues_from_the_offset(session: Session, wire: Callable[..., Any]) -> None:
    """Pause sends Stop; resume plays the same edition from where it stopped."""
    wire()
    digest = _voiced(session)
    player = {"token": f"report-{digest.id}", "offsetInMilliseconds": 5200, "playerActivity": "STOPPED"}

    paused = _ask(envelope(intent("AMAZON.PauseIntent")))
    resumed = _ask(envelope(intent("AMAZON.ResumeIntent"), audio=player))

    assert paused["directives"] == [{"type": "AudioPlayer.Stop"}]
    assert resumed["directives"][0]["audioItem"]["stream"]["offsetInMilliseconds"] == 5200


def test_next_and_previous_move_between_stories(session: Session, wire: Callable[..., Any]) -> None:
    """Story starts come from the stored segment timings."""
    wire()
    digest = _voiced(session)
    inside_first = {"token": f"report-{digest.id}", "offsetInMilliseconds": 6000, "playerActivity": "PLAYING"}
    inside_second = {"token": f"report-{digest.id}", "offsetInMilliseconds": 10000, "playerActivity": "PLAYING"}

    following = _ask(envelope(intent("AMAZON.NextIntent"), audio=inside_first))
    previous = _ask(envelope(intent("AMAZON.PreviousIntent"), audio=inside_second))
    last = _ask(envelope(intent("AMAZON.NextIntent"), audio=inside_second))
    again = _ask(envelope(intent("AMAZON.StartOverIntent"), audio=inside_second))

    assert following["directives"][0]["audioItem"]["stream"]["offsetInMilliseconds"] == 9000
    assert previous["directives"][0]["audioItem"]["stream"]["offsetInMilliseconds"] == 0
    assert "última historia" in last["outputSpeech"]["text"]
    assert again["directives"][0]["audioItem"]["stream"]["offsetInMilliseconds"] == 0


@pytest.mark.parametrize("name", ["AMAZON.LoopOnIntent", "AMAZON.ShuffleOnIntent", "AMAZON.RepeatIntent"])
def test_unsupported_player_commands_are_declined(session: Session, wire: Callable[..., Any], name: str) -> None:
    """Commands the reports do not support are answered, not ignored."""
    wire()

    reply = _ask(envelope(intent(name)))

    assert "no está disponible" in reply["outputSpeech"]["text"]


def test_help_stop_and_fallback(session: Session, wire: Callable[..., Any]) -> None:
    """Help keeps the session; stop and cancel stop the audio; fallback explains itself."""
    wire()

    helped = _ask(envelope(intent("AMAZON.HelpIntent")))
    stopped = _ask(envelope(intent("AMAZON.StopIntent")))
    fallback = _ask(envelope(intent("AMAZON.FallbackIntent")))

    assert helped["shouldEndSession"] is False
    assert stopped["directives"] == [{"type": "AudioPlayer.Stop"}] and stopped["shouldEndSession"] is True
    assert "último informe" in fallback["outputSpeech"]["text"]


@pytest.mark.parametrize(
    "kind", ["AudioPlayer.PlaybackStarted", "AudioPlayer.PlaybackNearlyFinished", "SessionEndedRequest"]
)
def test_player_events_get_an_empty_answer(session: Session, wire: Callable[..., Any], kind: str) -> None:
    """Events never carry speech."""
    wire()

    assert _ask(envelope({"type": kind})) == {}


def test_a_foreign_skill_or_user_is_refused(session: Session, wire: Callable[..., Any]) -> None:
    """Only the configured skill and the allowed users are served."""
    wire()

    other_skill = client.post("/alexa", content=raw(envelope({"type": "LaunchRequest"}, skill_id="amzn1.other")))
    other_user = client.post("/alexa", content=raw(envelope({"type": "LaunchRequest"}, user_id="amzn1.stranger")))

    assert other_skill.status_code == 403 and other_user.status_code == 403


def test_an_unverified_request_is_refused(session: Session, wire: Callable[..., Any]) -> None:
    """A failed signature check answers 400 without handling the request."""
    verifier, _ = wire()
    verifier.fail = True

    response = client.post("/alexa", content=raw(envelope({"type": "LaunchRequest"})))

    assert response.status_code == 400


def test_an_unconfigured_skill_answers_503(session: Session, wire: Callable[..., Any]) -> None:
    """Without a skill id the endpoint is off."""
    wire(alexa_skill_id="")

    assert client.post("/alexa", content=raw(envelope({"type": "LaunchRequest"}))).status_code == 503


def test_the_signed_link_serves_a_valid_mp3_and_caches_it(session: Session, wire: Callable[..., Any]) -> None:
    """The MP3 is encoded from the stored WAV once, then served from storage."""
    _, storage = wire()
    digest = make_report(session, with_audio=True)
    storage.files["report.wav"] = wav_bytes(silence(2000), 24_000)
    exp, sig = sign_audio_link(digest.id, SECRET, 3600, NOW)

    first = client.get(f"/alexa/audio/{digest.id}.mp3", params={"exp": exp, "sig": sig})
    second = client.get(f"/alexa/audio/{digest.id}.mp3", params={"exp": exp, "sig": sig})

    assert first.status_code == 200 and first.headers["content-type"] == "audio/mpeg"
    assert first.content[:3] == b"ID3" or first.content[0] == 0xFF
    assert second.content == first.content and "report.mp3" in storage.files


def test_a_forged_or_expired_link_is_refused(session: Session, wire: Callable[..., Any]) -> None:
    """The signature binds the edition and the expiry."""
    wire()
    digest = make_report(session, with_audio=True)
    exp, sig = sign_audio_link(digest.id, SECRET, 3600, NOW)
    old_exp, old_sig = sign_audio_link(digest.id, SECRET, -10, NOW)

    assert client.get(f"/alexa/audio/{digest.id}.mp3", params={"exp": exp, "sig": "0" * 64}).status_code == 403
    assert client.get(f"/alexa/audio/{digest.id + 1}.mp3", params={"exp": exp, "sig": sig}).status_code == 403
    assert client.get(f"/alexa/audio/{digest.id}.mp3", params={"exp": old_exp, "sig": old_sig}).status_code == 403


def test_a_byte_range_is_served_partially(session: Session, wire: Callable[..., Any]) -> None:
    """Players that seek ask for a range; the answer is 206 with Content-Range."""
    _, storage = wire()
    digest = make_report(session, with_audio=True)
    storage.files["report.wav"] = wav_bytes(silence(2000), 24_000)
    exp, sig = sign_audio_link(digest.id, SECRET, 3600, NOW)
    url = f"/alexa/audio/{digest.id}.mp3"

    whole = client.get(url, params={"exp": exp, "sig": sig}).content
    part = client.get(url, params={"exp": exp, "sig": sig}, headers={"Range": "bytes=10-19"})
    beyond = client.get(url, params={"exp": exp, "sig": sig}, headers={"Range": f"bytes={len(whole)}-"})

    assert part.status_code == 206 and part.content == whole[10:20]
    assert part.headers["content-range"] == f"bytes 10-19/{len(whole)}"
    assert beyond.status_code == 416


def test_only_16_bit_wav_is_encoded() -> None:
    """The synthesizer writes 16-bit PCM; anything else is refused, not mangled."""
    import io
    import wave

    from app.services.mp3 import mp3_name, wav_to_mp3

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(8000)
        handle.writeframes(bytes(800))

    with pytest.raises(ValueError):
        wav_to_mp3(buffer.getvalue(), 64)
    assert mp3_name("/data/audio/report-1.wav") == "/data/audio/report-1.mp3"
