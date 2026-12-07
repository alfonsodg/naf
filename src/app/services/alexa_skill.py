"""Spanish voice skill for Alexa: play the newest report or ask for a new one (#69).

The handler turns one verified Alexa request into one Alexa response. It never
runs a long operation itself: generating a report or its audio is handed to
the background tasks (#67) through the two callbacks the route provides.
Playback uses the AudioPlayer interface with a signed MP3 link; "next" and
"previous" jump between stories using the segment timings stored with the
audio.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import AudioAsset, Digest
from app.services.audio import AudioService
from app.services.audio_links import audio_link

WELCOME = "Bienvenido a tu radar de noticias. Puedes decir: pon el último informe, o prepara un informe nuevo."
REPROMPT = "¿Quieres el último informe o uno nuevo?"
HELP = (
    "Di: pon el último informe, para escucharlo. Di: prepara un informe nuevo, para crear uno con lo "
    "publicado desde el último. Mientras suena puedes decir: siguiente, anterior, pausa o continúa."
)
FALLBACK = "No te entendí. Puedes decir: pon el último informe, o prepara un informe nuevo."
NO_REPORT = "Todavía no hay informes. Di: prepara un informe nuevo, para crear el primero."
PREPARING_AUDIO = "El informe más reciente todavía no tiene audio. Lo estoy preparando; pídemelo en unos minutos."
NEW_REPORT = (
    "Estoy preparando un informe nuevo con lo publicado desde el último, con su audio. "
    "Pídeme el último informe en unos minutos."
)
LAST_STORY = "Es la última historia del informe."
UNSUPPORTED = "Esa opción no está disponible en los informes."
TOKEN_PREFIX = "report-"  # noqa: S105 - a stream token prefix, not a secret
STOP_INTENTS = {"AMAZON.PauseIntent", "AMAZON.StopIntent", "AMAZON.CancelIntent"}
UNSUPPORTED_INTENTS = {
    "AMAZON.LoopOnIntent",
    "AMAZON.LoopOffIntent",
    "AMAZON.ShuffleOnIntent",
    "AMAZON.ShuffleOffIntent",
    "AMAZON.RepeatIntent",
}
CONTROLLER = {
    "PlaybackController.PlayCommandIssued": "AMAZON.ResumeIntent",
    "PlaybackController.PauseCommandIssued": "AMAZON.PauseIntent",
    "PlaybackController.NextCommandIssued": "AMAZON.NextIntent",
    "PlaybackController.PreviousCommandIssued": "AMAZON.PreviousIntent",
}


def reply(
    speech: str | None = None,
    *,
    end: bool = True,
    directives: list[dict[str, Any]] | None = None,
    reprompt: str | None = None,
) -> dict[str, Any]:
    """Build one Alexa response envelope."""
    body: dict[str, Any] = {}
    if speech:
        body["outputSpeech"] = {"type": "PlainText", "text": speech}
    if reprompt:
        body["reprompt"] = {"outputSpeech": {"type": "PlainText", "text": reprompt}}
    if directives:
        body["directives"] = directives
    if speech or directives:
        body["shouldEndSession"] = end
    return {"version": "1.0", "response": body}


class AlexaSkill:
    """Answer one Alexa request for the single NAF user."""

    def __init__(
        self,
        session: Session,
        settings: Settings,
        now: datetime,
        start_audio: Callable[[int], None],
        start_report: Callable[[], None],
    ) -> None:
        """Bind the handler to storage, settings, the clock, and the task starters."""
        self.session = session
        self.settings = settings
        self.now = now
        self.start_audio = start_audio
        self.start_report = start_report

    def handle(self, body: dict[str, Any]) -> dict[str, Any]:
        """Route a request by type; events get an empty answer."""
        request = body.get("request") or {}
        kind = str(request.get("type", ""))
        player = (body.get("context") or {}).get("AudioPlayer") or {}
        if kind == "LaunchRequest":
            return reply(WELCOME, end=False, reprompt=REPROMPT)
        if kind == "IntentRequest":
            return self.intent(str((request.get("intent") or {}).get("name", "")), player)
        if kind in CONTROLLER:
            answer = self.intent(CONTROLLER[kind], player)
            answer["response"].pop("outputSpeech", None)
            return answer
        return reply()

    def intent(self, name: str, player: dict[str, Any]) -> dict[str, Any]:
        """Answer one intent."""
        if name == "UltimoInformeIntent":
            return self.latest()
        if name == "NuevoInformeIntent":
            self.start_report()
            return reply(NEW_REPORT)
        if name in STOP_INTENTS:
            return reply(directives=[{"type": "AudioPlayer.Stop"}])
        if name in UNSUPPORTED_INTENTS:
            return reply(UNSUPPORTED)
        if name == "AMAZON.HelpIntent":
            return reply(HELP, end=False, reprompt=REPROMPT)
        if name in {"AMAZON.ResumeIntent", "AMAZON.NextIntent", "AMAZON.PreviousIntent", "AMAZON.StartOverIntent"}:
            return self.navigate(name, player)
        return reply(FALLBACK, end=False, reprompt=REPROMPT)

    def latest(self) -> dict[str, Any]:
        """Play the newest ready edition, or start its audio when it has none."""
        digest = (
            self.session.execute(
                select(Digest)
                .where(Digest.status == "ready")
                .order_by(Digest.created_at.desc(), Digest.id.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if digest is None:
            return reply(NO_REPORT)
        report_id = cast(int, digest.id)
        if AudioService.latest_asset(self.session, report_id) is None:
            self.start_audio(report_id)
            return reply(PREPARING_AUDIO)
        return reply(f"Reproduciendo: {digest.title}.", directives=[self.play(report_id, 0)])

    def navigate(self, name: str, player: dict[str, Any]) -> dict[str, Any]:
        """Resume, jump to the next or previous story, or start over."""
        report_id = _report_of(str(player.get("token", "")))
        if report_id is None:
            return self.latest()
        offset = int(player.get("offsetInMilliseconds") or 0)
        if name == "AMAZON.StartOverIntent":
            return reply(directives=[self.play(report_id, 0)])
        if name == "AMAZON.ResumeIntent":
            return reply(directives=[self.play(report_id, offset)])
        starts = self.story_starts(report_id)
        if name == "AMAZON.NextIntent":
            ahead = [start for start in starts if start > offset]
            if not ahead:
                return reply(LAST_STORY)
            return reply(directives=[self.play(report_id, ahead[0])])
        current = max([start for start in starts if start <= offset], default=0)
        before = [start for start in starts if start < current]
        return reply(directives=[self.play(report_id, before[-1] if before else 0)])

    def story_starts(self, report_id: int) -> list[int]:
        """Return the start of each story in milliseconds, in playback order."""
        asset = (
            self.session.execute(
                select(AudioAsset).where(AudioAsset.digest_id == report_id).order_by(AudioAsset.id.desc()).limit(1)
            )
            .scalars()
            .first()
        )
        starts: dict[int, float] = {}
        for segment in cast(list[dict[str, Any]], (asset.segments if asset else None) or []):
            story = segment.get("story_index")
            if isinstance(story, int):
                starts[story] = min(starts.get(story, float("inf")), float(segment.get("start_seconds", 0)))
        return sorted(round(value * 1000) for value in starts.values())

    def play(self, report_id: int, offset_ms: int) -> dict[str, Any]:
        """Build the Play directive for one edition from one offset."""
        url = audio_link(
            self.settings.public_url,
            report_id,
            self.settings.alexa_audio_secret,
            self.settings.alexa_audio_ttl_seconds,
            self.now,
        )
        stream = {"url": url, "token": f"{TOKEN_PREFIX}{report_id}", "offsetInMilliseconds": max(0, offset_ms)}
        return {"type": "AudioPlayer.Play", "playBehavior": "REPLACE_ALL", "audioItem": {"stream": stream}}


def _report_of(token: str) -> int | None:
    """Read the edition id from a stream token."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    try:
        return int(token[len(TOKEN_PREFIX) :])
    except ValueError:
        return None
