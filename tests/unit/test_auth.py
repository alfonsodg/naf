"""Login view, first-run setup, account view, and the session guard (#70)."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.reading_fixtures import settings_with

from app.db.base import Base
from app.db.session import get_session
from app.main import app
from app.routers import auth, auth_guard, ui_support
from app.services.auth import LoginThrottle, UserStore, hash_password, setup_code, verify_password

BASE = "https://testserver"
ORIGIN = {"Origin": BASE}
PASSWORD = "una-clave-larga-del-dueño"


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """Serve the app from a fresh database with the guard turned on."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    opened = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    app.dependency_overrides[get_session] = lambda: opened
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    config = settings_with(auth_required=True, session_secret="s" * 32, api_token="api-token-for-scripts")
    monkeypatch.setattr(auth_guard, "app_settings", config)
    monkeypatch.setattr(auth_guard, "SessionLocal", factory)
    monkeypatch.setattr(auth, "app_settings", config)
    monkeypatch.setattr(ui_support, "app_settings", config)
    monkeypatch.setattr(auth, "THROTTLE", LoginThrottle(max_failures=3, window_seconds=300))
    try:
        yield opened
    finally:
        app.dependency_overrides.clear()
        opened.close()
        engine.dispose()


def _client() -> TestClient:
    """A browser-like client on HTTPS that keeps cookies and does not follow redirects."""
    return TestClient(app, base_url=BASE, follow_redirects=False)


def _owner(session: Session) -> None:
    """Store the owner's account."""
    UserStore(session).create("alfonso", PASSWORD)


def _login(client: TestClient, password: str = PASSWORD, **extra: Any) -> Any:
    """Post the login form."""
    return client.post("/login", data={"username": "alfonso", "password": password, **extra}, headers=ORIGIN)


def test_passwords_are_salted_scrypt_hashes() -> None:
    """Two hashes of the same password differ, and only the right password verifies."""
    first, second = hash_password(PASSWORD), hash_password(PASSWORD)

    assert first.startswith("scrypt$") and first != second and PASSWORD not in first
    assert verify_password(PASSWORD, first) and not verify_password("otra", first)
    assert not verify_password(PASSWORD, "garbage")


def test_without_a_user_every_page_leads_to_setup(session: Session) -> None:
    """A fresh instance asks for its first account."""
    client = _client()

    assert client.get("/read").headers["location"] == "/login?next=%2Fread"
    assert client.get("/login").headers["location"] == "/setup"
    assert "Código de instalación" in client.get("/setup").text


def test_setup_needs_the_one_time_code_and_then_closes(session: Session) -> None:
    """The first account is created with the logged code; afterwards setup is gone."""
    client = _client()
    form = {"username": "alfonso", "password": PASSWORD, "confirm": PASSWORD}

    refused = client.post("/setup", data={**form, "code": "wrong"}, headers=ORIGIN)
    created = client.post("/setup", data={**form, "code": setup_code()}, headers=ORIGIN)

    assert refused.status_code == 400 and "código" in refused.text.lower()
    assert created.status_code == 303 and created.headers["location"] == "/"
    assert UserStore(session).count() == 1
    assert client.get("/").status_code == 200
    assert client.get("/setup").headers["location"] == "/login"


def test_setup_rejects_a_short_or_mismatched_password(session: Session) -> None:
    """The owner's password is at least 12 characters and typed twice."""
    client = _client()

    short = client.post(
        "/setup",
        data={"code": setup_code(), "username": "alfonso", "password": "corta", "confirm": "corta"},
        headers=ORIGIN,
    )
    mismatch = client.post(
        "/setup",
        data={"code": setup_code(), "username": "alfonso", "password": PASSWORD, "confirm": "otra cosa"},
        headers=ORIGIN,
    )

    assert short.status_code == 400 and mismatch.status_code == 400
    assert UserStore(session).count() == 0


def test_login_returns_to_the_requested_page_with_a_safe_cookie(session: Session) -> None:
    """A login sends the user back to a local page and sets a hardened cookie."""
    _owner(session)
    client = _client()

    response = _login(client, next="/read?status=all")
    cookie = response.headers["set-cookie"].lower()

    assert response.status_code == 303 and response.headers["location"] == "/read?status=all"
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/").status_code == 200


def test_login_never_redirects_off_site(session: Session) -> None:
    """An absolute or protocol-relative next falls back to the home page."""
    _owner(session)

    for target in ("https://evil.test/", "//evil.test/", "javascript:alert(1)"):
        assert _login(_client(), next=target).headers["location"] == "/"


def test_wrong_credentials_are_explained_and_throttled(session: Session) -> None:
    """A failure says so in Spanish; after the limit even the right password waits."""
    _owner(session)
    client = _client()

    failures = [_login(client, password="mala") for _ in range(3)]
    blocked = _login(client)

    assert all(response.status_code == 401 for response in failures)
    assert "Usuario o clave incorrectos" in failures[0].text
    assert blocked.status_code == 429 and "Demasiados intentos" in blocked.text


def test_logout_ends_the_session(session: Session) -> None:
    """After logout the pages ask for the login again."""
    _owner(session)
    client = _client()
    _login(client)

    client.post("/logout", headers=ORIGIN)

    assert client.get("/").headers["location"] == "/login?next=%2F"


def test_the_account_view_changes_the_password(session: Session) -> None:
    """The current password is required; the new one works at the next login."""
    _owner(session)
    client = _client()
    _login(client)
    new = "otra-clave-larga-y-nueva"

    wrong = client.post("/account", data={"current": "mala", "password": new, "confirm": new}, headers=ORIGIN)
    changed = client.post("/account", data={"current": PASSWORD, "password": new, "confirm": new}, headers=ORIGIN)
    client.post("/logout", headers=ORIGIN)

    assert wrong.status_code == 400 and changed.status_code == 200 and "actualizada" in changed.text
    assert _login(_client(), password=PASSWORD).status_code == 401
    assert _login(_client(), password=new).status_code == 303


def test_a_cross_site_form_post_is_refused(session: Session) -> None:
    """A logged-in browser cannot be made to post from another origin."""
    _owner(session)
    client = _client()
    _login(client)

    forged = client.post("/ui/entries/mark-all-read", data={}, headers={"Origin": "https://evil.test"})

    assert forged.status_code == 403


def test_the_api_answers_401_or_accepts_the_bearer_token(session: Session) -> None:
    """Scripts use the token; anonymous API calls get JSON, not a redirect."""
    client = _client()

    anonymous = client.get("/api/v1/tasks/1")
    with_token = client.get("/api/v1/tasks/1", headers={"Authorization": "Bearer api-token-for-scripts"})
    bad_token = client.get("/api/v1/tasks/1", headers={"Authorization": "Bearer nope"})

    assert anonymous.status_code == 401 and anonymous.json()["detail"]["error"]["code"] == "AUTH_REQUIRED"
    assert with_token.status_code == 404
    assert bad_token.status_code == 401


def test_public_paths_stay_public(session: Session) -> None:
    """Health, static files, the login view, and Alexa need no session."""
    client = _client()

    assert client.get("/health").status_code == 200
    assert client.get("/static/tokens.css").status_code == 200
    assert client.post("/alexa", content=b"{}").status_code in (400, 503)


def test_the_login_page_uses_the_site_design(session: Session) -> None:
    """The view is a page of NAF, with labelled fields, not a browser prompt."""
    _owner(session)

    page = _client().get("/login?next=/read").text

    assert '<form method="post" action="/login"' in page
    assert 'autocomplete="username"' in page and 'autocomplete="current-password"' in page
    assert 'name="next" value="/read"' in page and "/static/tokens.css" in page


def test_the_signed_in_navigation_offers_account_and_logout(session: Session) -> None:
    """Account and logout appear only with a session; the login view shows no menu."""
    _owner(session)
    client = _client()
    anonymous = client.get("/login").text
    _login(client)

    page = client.get("/").text

    assert 'href="/account"' in page and 'action="/logout"' in page
    assert 'href="/read"' not in anonymous


def test_the_proxy_limits_login_attempts_but_not_the_page() -> None:
    """Opening the login view must never hit the attempt limit; posting it does."""
    from pathlib import Path

    conf = (Path(__file__).resolve().parents[2] / "deploy" / "proxy" / "nginx.conf").read_text(encoding="utf-8")

    assert "auth_basic" not in conf
    assert "map $request_method $login_attempt" in conf
    assert "limit_req_zone $login_attempt zone=login" in conf
