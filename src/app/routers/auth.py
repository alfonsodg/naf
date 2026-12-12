"""Login, logout, first-run setup, and account views (#70).

The owner chooses his username and password in these views; nothing about the
account lives in configuration files. Setup exists only while no account does,
and asks for the one-time code the service wrote to its log.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.core.config import settings as app_settings
from app.db.session import get_session
from app.routers.auth_guard import SESSION_COOKIE
from app.routers.ui_support import field, render
from app.services.auth import (
    LoginThrottle,
    UserStore,
    check_setup_code,
    forget_setup_code,
    make_session,
    password_problem,
    setup_code,
    username_problem,
)

router = APIRouter()
SessionDep = Annotated[Session, Depends(get_session)]
THROTTLE = LoginThrottle(app_settings.login_max_failures, app_settings.login_window_seconds)
BAD_LOGIN = "Usuario o clave incorrectos."
TOO_MANY = "Demasiados intentos fallidos. Espera unos minutos y vuelve a intentarlo."


def safe_next(value: str | None) -> str:
    """Return a local path to go to after login, never another site."""
    target = (value or "").strip()
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def client_of(request: Request) -> str:
    """Identify the client for the login limit, behind the two proxies."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def signed_in(response: Response, user_id: int, remember: bool) -> Response:
    """Attach a hardened session cookie to a response."""
    days = app_settings.session_days
    response.set_cookie(
        SESSION_COOKIE,
        make_session(user_id, days, app_settings.session_secret),
        max_age=days * 86400 if remember else None,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/login", response_model=None)
async def login_page(request: Request, session: SessionDep) -> Response:
    """Show the login view, or the setup view on a fresh instance."""
    if UserStore(session).count() == 0:
        return RedirectResponse("/setup", status_code=303)
    return render(request, "login.html", {"next": safe_next(request.query_params.get("next")), "error": None})


@router.post("/login", response_model=None)
async def login(request: Request, session: SessionDep) -> Response:
    """Check the credentials, with a per-client limit on failures."""
    form = await request.form()
    target = safe_next(field(form, "next"))
    client = client_of(request)
    context: dict[str, Any] = {"next": target, "username": field(form, "username")}
    if THROTTLE.blocked(client):
        return render(request, "login.html", {**context, "error": TOO_MANY}, status_code=429)
    user = UserStore(session).authenticate(field(form, "username").strip(), field(form, "password"))
    if user is None:
        THROTTLE.fail(client)
        return render(request, "login.html", {**context, "error": BAD_LOGIN}, status_code=401)
    THROTTLE.clear(client)
    return signed_in(RedirectResponse(target, status_code=303), int(user.id), field(form, "remember") == "1")


@router.post("/logout", response_model=None)
async def logout() -> Response:
    """End the session."""
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return response


@router.get("/setup", response_model=None)
async def setup_page(request: Request, session: SessionDep) -> Response:
    """Ask for the first account; closed once one exists."""
    if UserStore(session).count() > 0:
        return RedirectResponse("/login", status_code=303)
    setup_code()
    return render(request, "setup.html", {"error": None, "username": ""})


@router.post("/setup", response_model=None)
async def setup(request: Request, session: SessionDep) -> Response:
    """Create the first account with the one-time code and sign it in."""
    store = UserStore(session)
    if store.count() > 0:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    username = field(form, "username").strip()
    problem = (
        (None if check_setup_code(field(form, "code")) else "El código de instalación no es correcto.")
        or username_problem(username)
        or password_problem(field(form, "password"), field(form, "confirm"))
    )
    if problem:
        return render(request, "setup.html", {"error": problem, "username": username}, status_code=400)
    user = store.create(username, field(form, "password"))
    forget_setup_code()
    return signed_in(RedirectResponse("/", status_code=303), int(user.id), remember=True)


@router.get("/account", response_model=None)
async def account_page(request: Request) -> Response:
    """Show the account view."""
    return render(request, "account.html", {"error": None, "notice": None})


@router.post("/account", response_model=None)
async def change_password(request: Request, session: SessionDep) -> Response:
    """Change the signed-in account's password after checking the current one."""
    form = await request.form()
    store = UserStore(session)
    username = str(getattr(request.state, "user", ""))
    user = store.authenticate(username, field(form, "current"))
    problem = (
        "La clave actual no es correcta."
        if user is None
        else password_problem(field(form, "password"), field(form, "confirm"))
    )
    if problem or user is None:
        return render(request, "account.html", {"error": problem, "notice": None}, status_code=400)
    store.set_password(user, field(form, "password"))
    return render(request, "account.html", {"error": None, "notice": "Clave actualizada."})
