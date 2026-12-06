"""Helpers of the reading pages: filters, pagination, entry view, safe redirects (#66)."""

from math import ceil
from typing import Any
from urllib.parse import urlencode, urlsplit

from starlette.datastructures import QueryParams

from app.services.reading import EntryQuery, safe_content

READER_ERROR = "No se pudo consultar el lector de fuentes. Comprueba que el motor de lectura esté disponible."
READING_NOTICES = {"all-read": "Las entradas quedaron marcadas como leídas."}
SOURCE_NOTICES = {
    "refreshed": "Se pidió al motor de lectura que consulte la fuente ahora.",
    "paused": "Fuente en pausa. Sus entradas se conservan.",
    "resumed": "Fuente reanudada.",
    "deleted": "Fuente eliminada junto con sus entradas.",
}
SOURCE_ACTION_ERRORS = {
    "reader": READER_ERROR,
    "missing": "No existe ninguna fuente con ese identificador.",
    "add-empty": "Escribe la dirección del feed que quieres añadir.",
    "add-rejected": "Ninguna fuente respondió con entradas válidas, así que no se añadió nada.",
    "intake-empty": "No se encontró ninguna dirección de feed para importar.",
    "intake-invalid": "El archivo no es un OPML válido.",
    "intake-large": "El archivo supera el tamaño permitido para una importación.",
    "delete-confirm": "Confirma la eliminación desde su página antes de borrar una fuente.",
}
STATUS_FILTERS = {"unread": False, "read": True, "all": None}
LOCAL_PREFIXES = ("/read", "/sources", "/reports")
FILTER_KEYS = ("search", "feed_id", "category_id", "folder", "status", "starred")
DEFAULT_NEXT = "/read"


def optional_int(value: str | None) -> int | None:
    """Read a positive integer from a form or query value, ignoring anything else."""
    try:
        number = int(value or "")
    except ValueError:
        return None
    return number if number > 0 else None


def list_filters(params: QueryParams) -> tuple[EntryQuery, dict[str, str], int]:
    """Translate the list's query string into the entry query, the form state, and the page."""
    status = params.get("status", "unread")
    if status not in STATUS_FILTERS:
        status = "unread"
    folder = params.get("folder", "").strip()
    state = {
        "search": params.get("search", "").strip(),
        "feed_id": str(optional_int(params.get("feed_id")) or ""),
        "category_id": str(optional_int(params.get("category_id")) or ""),
        "folder": folder,
        "status": status,
        "starred": "1" if params.get("starred") == "1" else "",
    }
    query = EntryQuery(
        folders=[folder] if folder else None,
        feed_id=optional_int(state["feed_id"]),
        category_id=optional_int(state["category_id"]),
        search=state["search"] or None,
        read=STATUS_FILTERS[status],
        starred=True if state["starred"] else None,
        newest_first=True,
    )
    return query, state, optional_int(params.get("page")) or 1


def page_links(state: dict[str, str], page: int, total: int, size: int) -> dict[str, Any]:
    """Build the previous and next links that keep the current filters."""
    last = max(1, ceil(total / size)) if total else 1
    kept = {key: value for key, value in state.items() if value and key in FILTER_KEYS}

    def link(number: int) -> str:
        return "/read?" + urlencode({**kept, "page": number})

    return {
        "page": page,
        "last": last,
        "previous": link(page - 1) if page > 1 else None,
        "next": link(page + 1) if page < last else None,
    }


def entry_view(entry: dict[str, Any]) -> dict[str, Any]:
    """Add the sanitized HTML and the media kind of each enclosure to one entry."""
    enclosures = []
    for enclosure in entry.get("enclosures") or []:
        mime = str(enclosure.get("mime_type") or "")
        kind = "audio" if mime.startswith("audio/") else "video" if mime.startswith("video/") else "file"
        enclosures.append({**enclosure, "kind": kind})
    return {**entry, "content_html": safe_content(entry.get("content")), "enclosures": enclosures}


def safe_next(value: str | None) -> str:
    """Return a local path to go back to, never an external or traversing one."""
    target = (value or "").strip()
    parts = urlsplit(target)
    local = target.startswith("/") and not target.startswith("//") and not parts.scheme and not parts.netloc
    if not local or ".." in parts.path or not parts.path.startswith(LOCAL_PREFIXES):
        return DEFAULT_NEXT
    return target


def folders_by_url(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Group the stored folder rows by the feed URL they belong to."""
    grouped: dict[str, list[str]] = {}
    for row in rows:
        grouped.setdefault(str(row["feed_url"]), []).append(str(row["folder"]))
    return grouped


def classified_count(value: str | None) -> int:
    """Read how many entries a redirect reports as classified."""
    try:
        return max(0, int(value or "0"))
    except ValueError:
        return 0
