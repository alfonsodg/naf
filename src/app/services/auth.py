"""Accounts, passwords, sessions, and the first-run setup code (#70).

Passwords are stored as salted scrypt hashes from the standard library. A
session is a cookie carrying the user id, an expiry, and an HMAC-SHA256 over
both, so the server keeps no session table. While no account exists the
service holds a one-time setup code and writes it to its log; the setup view
asks for it, so nobody else can claim a freshly deployed instance.
"""

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import User

logger = get_logger(__name__)

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_LENGTH = 32
MIN_PASSWORD_LENGTH = 12
USERNAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_PROCESS_SECRET = secrets.token_hex(32)
_SETUP: dict[str, str] = {}


def _b64(data: bytes) -> str:
    """Encode bytes as unpadded URL-safe base64."""
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    """Decode unpadded URL-safe base64."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    """Return a salted scrypt hash in a self-describing format."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_LENGTH)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against a stored hash in constant time."""
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(digest)
        actual = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def password_problem(password: str, confirm: str) -> str | None:
    """Explain in Spanish why a new password is not acceptable, or return None."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"La clave debe tener al menos {MIN_PASSWORD_LENGTH} caracteres."
    if password != confirm:
        return "Las dos claves no coinciden."
    return None


def username_problem(username: str) -> str | None:
    """Explain in Spanish why a username is not acceptable, or return None."""
    if not 3 <= len(username) <= 50 or not set(username) <= USERNAME_CHARS:
        return "El usuario debe tener entre 3 y 50 letras, números, puntos, guiones o guiones bajos."
    return None


class UserStore:
    """Read and change the accounts."""

    def __init__(self, session: Session) -> None:
        """Bind the store to one session."""
        self.session = session

    def count(self) -> int:
        """Return how many accounts exist."""
        return int(self.session.execute(select(func.count()).select_from(User)).scalar_one())

    def get(self, user_id: int) -> User | None:
        """Return one account by id."""
        return self.session.get(User, user_id)

    def by_username(self, username: str) -> User | None:
        """Return one account by its username."""
        return self.session.execute(select(User).where(User.username == username)).scalars().first()

    def create(self, username: str, password: str) -> User:
        """Store a new account with a hashed password."""
        user = User(username=username, password_hash=hash_password(password))
        self.session.add(user)
        self.session.commit()
        return user

    def authenticate(self, username: str, password: str) -> User | None:
        """Return the account when the password matches, spending the same work otherwise."""
        user = self.by_username(username)
        if user is None:
            verify_password(password, hash_password("timing-equalizer"))
            return None
        return user if verify_password(password, str(user.password_hash)) else None

    def set_password(self, user: User, password: str) -> None:
        """Replace an account's password."""
        user.password_hash = hash_password(password)  # type: ignore[assignment]
        self.session.commit()


def _secret(configured: str) -> bytes:
    """Return the configured session secret, or this process's own."""
    return (configured or _PROCESS_SECRET).encode()


def make_session(user_id: int, days: int, secret: str, now: float | None = None) -> str:
    """Return a signed session value for one user."""
    expires = int((now or time.time()) + days * 86400)
    payload = f"{user_id}.{expires}"
    signature = hmac.new(_secret(secret), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def read_session(value: str, secret: str, now: float | None = None) -> int | None:
    """Return the user id of a valid, unexpired session value."""
    try:
        user_id, expires, signature = value.split(".")
        payload = f"{user_id}.{expires}"
        expected = hmac.new(_secret(secret), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature) or int(expires) < int(now or time.time()):
            return None
        return int(user_id)
    except (ValueError, AttributeError):
        return None


def setup_code() -> str:
    """Return the one-time code that guards the first-run setup, creating it once."""
    if "code" not in _SETUP:
        _SETUP["code"] = secrets.token_hex(4).upper()
        logger.warning("no account exists yet; open /setup and enter the setup code %s", _SETUP["code"])
    return _SETUP["code"]


def check_setup_code(candidate: str) -> bool:
    """Compare a typed setup code in constant time."""
    return hmac.compare_digest(candidate.strip().upper(), setup_code())


def forget_setup_code() -> None:
    """Drop the code once the first account exists."""
    _SETUP.pop("code", None)


class LoginThrottle:
    """Count failed logins per client in a sliding window."""

    def __init__(self, max_failures: int, window_seconds: int) -> None:
        """Bind the limit."""
        self.max_failures = max_failures
        self.window = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _recent(self, client: str) -> deque[float]:
        """Drop the failures older than the window and return the rest."""
        moments = self._failures[client]
        limit = datetime.now(UTC).timestamp() - self.window
        while moments and moments[0] < limit:
            moments.popleft()
        return moments

    def blocked(self, client: str) -> bool:
        """Report whether a client used up its attempts."""
        return len(self._recent(client)) >= self.max_failures

    def fail(self, client: str) -> None:
        """Record one failed attempt."""
        self._recent(client).append(datetime.now(UTC).timestamp())

    def clear(self, client: str) -> None:
        """Forget a client's failures after a successful login."""
        self._failures.pop(client, None)
