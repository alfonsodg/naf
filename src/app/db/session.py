"""Database engine and session factory for NAF-owned data."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    echo=settings.debug,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """Yield a request-scoped session, closing it on completion."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def get_session_factory(session: Annotated[Session, Depends(get_session)]) -> sessionmaker[Session]:
    """Return a factory bound to the request session's engine.

    A background task outlives its request, so it opens its own session; using
    the request session's engine keeps a test database override in effect.
    """
    return sessionmaker(bind=session.get_bind(), autoflush=False, expire_on_commit=False)
