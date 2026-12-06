"""Give the Miniflux reader the NAF design and a link back to NAF.

The reader stays the reading interface the plan keeps (decision 3); this module
only dresses it. Its stylesheet is NAF's own ``tokens.css`` followed by
``reader.css``, which maps the reader's custom properties to those tokens, so a
color exists in one file. The script adds one navigation link built with DOM
methods and a JSON-encoded address, never with HTML strings.
"""

import json
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.ports.feed_reader import FeedReader

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
READER_THEME = "system_sans_serif"
LINK_LABEL = "Informes NAF"

_SCRIPT = """(function () {
  "use strict";
  var list = document.querySelector(".header nav ul");
  if (!list || document.getElementById("naf-link")) { return; }
  var item = document.createElement("li");
  item.id = "naf-link";
  var link = document.createElement("a");
  link.href = %(url)s;
  link.textContent = %(label)s;
  item.appendChild(link);
  list.insertBefore(item, list.firstChild);
})();"""


def build_stylesheet(static_dir: Path = STATIC_DIR) -> str:
    """Join the NAF tokens and the reader mapping into one inline stylesheet."""
    tokens = (static_dir / "tokens.css").read_text(encoding="utf-8").strip()
    mapping = (static_dir / "reader.css").read_text(encoding="utf-8").strip()
    return f"{tokens}\n\n{mapping}\n"


def build_script(naf_url: str) -> str:
    """Return the script that links the reader back to NAF, or nothing without an address."""
    if not naf_url.strip():
        return ""
    return _SCRIPT % {"url": json.dumps(naf_url.strip()), "label": json.dumps(LINK_LABEL)}


async def apply_reader_theme(reader: FeedReader, settings: Settings) -> dict[str, Any]:
    """Apply the theme, the stylesheet, and the link to the token's user.

    The update sends the same three fields every time, so applying twice leaves
    the reader in the same state.
    """
    user = await reader.current_user()
    user_id = int(user["id"])
    stylesheet = build_stylesheet()
    script = build_script(settings.public_url)
    await reader.update_user(user_id, {"theme": READER_THEME, "stylesheet": stylesheet, "custom_js": script})
    return {"user_id": user_id, "theme": READER_THEME, "stylesheet_bytes": len(stylesheet), "link": bool(script)}
