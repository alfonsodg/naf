"""Pronunciation dictionary applied to the text a speech engine reads.

The dictionary maps a written term (a model name, an acronym, an anglicism) to
the form the voice should say. It only changes what is sent to the engine: the
stored report and the transcript keep the written text.
"""

import hashlib
import json
import re
from pathlib import Path

from app.core.exceptions import TTSError

TAG_LENGTH = 12


def load_dictionary(path: str) -> dict[str, str]:
    """Read a JSON object of term to spoken form; an empty path means no dictionary."""
    if not path:
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TTSError(f"the pronunciation dictionary cannot be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise TTSError("the pronunciation dictionary must be a JSON object")
    for term, spoken in raw.items():
        if not term or not isinstance(spoken, str):
            raise TTSError("every pronunciation entry needs a non-empty term and a text value")
    return dict(raw)


def apply_dictionary(text: str, mapping: dict[str, str]) -> str:
    """Replace each whole-word term by its spoken form, longest term first."""
    if not mapping:
        return text
    terms = sorted(mapping, key=len, reverse=True)
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(term) for term in terms) + r")(?!\w)")
    return pattern.sub(lambda match: mapping[match.group(0)], text)


def dictionary_tag(mapping: dict[str, str]) -> str:
    """Return a short content fingerprint, empty when there is no dictionary."""
    if not mapping:
        return ""
    canonical = json.dumps(mapping, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:TAG_LENGTH]
