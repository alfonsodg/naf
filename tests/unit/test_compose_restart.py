"""Every compose service comes back after a Docker daemon restart (#71)."""

import re
from pathlib import Path

COMPOSE = Path(__file__).resolve().parents[2] / "deploy" / "compose" / "docker-compose.yml"


def _services() -> dict[str, list[str]]:
    """Split the compose file into the lines of each service under `services:`."""
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    inside = False
    for line in COMPOSE.read_text(encoding="utf-8").splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("services:")
            current = None
            continue
        name = re.match(r"^  ([a-z][a-z0-9-]*):\s*$", line)
        if inside and name:
            current = name.group(1)
            blocks[current] = []
        elif inside and current:
            blocks[current].append(line)
    return blocks


def test_the_five_services_are_found() -> None:
    """The parser sees the stack the deployment guide describes."""
    assert set(_services()) == {"db", "miniflux-db", "miniflux", "naf", "proxy"}


def test_every_service_restarts_unless_stopped() -> None:
    """An upgrade or a reboot restarts the daemon; each service must start again on its own."""
    missing = [name for name, lines in _services().items() if "    restart: unless-stopped" not in lines]

    assert missing == []
