"""Session guard for every page and API route (#70).

A pure ASGI middleware, so it never interferes with background tasks or
streamed responses. Public paths pass through; a browser without a session is
sent to the login view with the page it asked for; an API client gets a JSON
401 unless it presents the bearer token. A state-changing request carried by
the session cookie must come from the same origin, which together with the
``SameSite=Lax`` cookie protects every form against cross-site posts.
"""

import hmac
from urllib.parse import urlencode, urlsplit

from fastapi.responses import JSONResponse, RedirectResponse
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import settings as app_settings
from app.db.session import SessionLocal
from app.schemas.errors import error_body
from app.services.auth import UserStore, read_session

SESSION_COOKIE = "naf_session"
PUBLIC_PATHS = {"/health", "/login", "/setup", "/favicon.ico", "/alexa"}
PUBLIC_PREFIXES = ("/static/", "/alexa/")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def is_public(path: str) -> bool:
    """Paths that work without a session."""
    health = f"{app_settings.api_prefix}/health"
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES) or path == health or path.startswith(health + "/")


def bearer_ok(request: Request) -> bool:
    """Accept the configured API token as a bearer credential."""
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    return bool(app_settings.api_token) and bool(token) and hmac.compare_digest(token, app_settings.api_token)


def same_origin(request: Request) -> bool:
    """A browser post must name this host as its origin (or referrer)."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return True
    return urlsplit(source).netloc.lower() == request.headers.get("host", "").lower()


def session_user(request: Request) -> str | None:
    """Return the username of a valid session cookie, or None."""
    user_id = read_session(request.cookies.get(SESSION_COOKIE, ""), app_settings.session_secret)
    if user_id is None:
        return None
    with SessionLocal() as session:
        user = UserStore(session).get(user_id)
        return str(user.username) if user is not None else None


class AuthGuard:
    """Require a session (or the API token) outside the public paths."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Let the request through, redirect it to the login view, or refuse it."""
        if scope["type"] != "http" or not app_settings.auth_required:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        path = request.url.path
        api = path.startswith(app_settings.api_prefix + "/")
        if is_public(path) or (api and bearer_ok(request)):
            await self.app(scope, receive, send)
            return
        user = session_user(request)
        if user is None:
            await self._deny(request, api)(scope, receive, send)
            return
        if request.method not in SAFE_METHODS and not same_origin(request):
            await JSONResponse(
                status_code=403,
                content={"detail": error_body("CROSS_SITE_REQUEST", "the request came from another site")},
            )(scope, receive, send)
            return
        scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)

    @staticmethod
    def _deny(request: Request, api: bool) -> JSONResponse | RedirectResponse:
        """Answer an anonymous request: JSON for the API, the login view for a browser."""
        if api:
            return JSONResponse(status_code=401, content={"detail": error_body("AUTH_REQUIRED", "sign in first")})
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse("/login?" + urlencode({"next": target}), status_code=303)
