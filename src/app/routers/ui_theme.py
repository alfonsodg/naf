"""Presentation helpers for the web pages: content kinds and the home counters.

A story's publication type picks a color family and a Spanish label, so the
page never shows color without text. The counters read only NAF's own table of
editions, so the home page needs neither the reader nor the generator.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Digest

# Publication type, as the generator and the classifier write it, to the color
# family the stylesheet defines and the label the page prints.
KINDS: dict[str, tuple[str, str]] = {
    "release": ("release", "Lanzamiento"),
    "announcement": ("release", "Anuncio"),
    "news": ("news", "Noticia"),
    "research": ("research", "Investigación"),
    "paper": ("research", "Investigación"),
    "opinion": ("analysis", "Opinión"),
    "analysis": ("analysis", "Análisis"),
}
OTHER_KIND = "other"
NO_TYPE_LABEL = "Sin tipo"


def story_kind(pub_type: str | None) -> tuple[str, str]:
    """Return the color family and the Spanish label of one publication type.

    An unknown type keeps its own text as the label and the neutral family, so
    an open vocabulary is shown as it was written.
    """
    if not pub_type or not pub_type.strip():
        return OTHER_KIND, NO_TYPE_LABEL
    return KINDS.get(pub_type.strip().lower(), (OTHER_KIND, pub_type.strip()))


def report_counts(session: Session) -> dict[str, int]:
    """Count the stored editions, the ready ones, and the ones with audio."""
    total = session.execute(select(func.count()).select_from(Digest)).scalar_one()
    ready = session.execute(select(func.count()).select_from(Digest).where(Digest.status == "ready")).scalar_one()
    with_audio = session.execute(
        select(func.count()).select_from(Digest).where(Digest.has_audio.is_(True))
    ).scalar_one()
    return {"total": int(total), "ready": int(ready), "with_audio": int(with_audio)}
