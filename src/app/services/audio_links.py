"""Temporary signed links to an edition's MP3, for clients that cannot log in (#69).

Alexa downloads the audio itself and cannot send the proxy's credentials, so
the link carries an expiry and an HMAC-SHA256 of the edition and that expiry.
Changing either invalidates the link; the secret never leaves the server.
"""

import hashlib
import hmac
from datetime import datetime


def _digest(report_id: int, expires: int, secret: str) -> str:
    """Return the hex HMAC that binds one edition to one expiry."""
    message = f"{report_id}:{expires}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def sign_audio_link(report_id: int, secret: str, ttl_seconds: int, now: datetime) -> tuple[int, str]:
    """Return the expiry (Unix seconds) and the signature of a new link."""
    if not secret:
        raise ValueError("an audio link needs a configured secret")
    expires = int(now.timestamp()) + ttl_seconds
    return expires, _digest(report_id, expires, secret)


def audio_link_valid(report_id: int, expires: int, signature: str, secret: str, now: datetime) -> bool:
    """Accept a link only with the right signature and before its expiry."""
    if not secret or expires < int(now.timestamp()):
        return False
    return hmac.compare_digest(_digest(report_id, expires, secret), signature)


def audio_link(base_url: str, report_id: int, secret: str, ttl_seconds: int, now: datetime) -> str:
    """Build the full HTTPS link Alexa streams."""
    expires, signature = sign_audio_link(report_id, secret, ttl_seconds, now)
    return f"{base_url.rstrip('/')}/alexa/audio/{report_id}.mp3?exp={expires}&sig={signature}"
