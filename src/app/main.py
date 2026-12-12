"""API entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.logging import configure_logging, get_logger
from app.db.session import SessionLocal
from app.routers import (
    alexa,
    auth,
    classification,
    entries,
    feeds,
    health,
    ingestion_runs,
    maintenance,
    metrics,
    relations,
    reports,
    tasks,
    ui,
    ui_feeds,
    ui_reading,
)
from app.routers.auth_guard import AuthGuard
from app.services.auth import UserStore, setup_code
from app.services.tasks import recover_interrupted

logger = get_logger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Configure logging on startup and record the effective configuration."""
    configure_logging()
    logger.info("starting %s %s", settings.app_name, settings.app_version)
    _recover_tasks()
    _announce_setup()
    yield
    logger.info("stopping %s", settings.app_name)


def _recover_tasks() -> None:
    """Fail the background tasks a restart interrupted, so they can be retried (#67).

    A database that is not reachable yet must not stop the service from
    starting: the failure is logged and the tasks stay as they are.
    """
    try:
        with SessionLocal() as session:
            count = recover_interrupted(session)
    except Exception:  # startup must not depend on the database being ready
        logger.warning("could not recover interrupted background tasks", exc_info=True)
        return
    if count:
        logger.info("marked %s interrupted background tasks as failed", count)


def _announce_setup() -> None:
    """Log the one-time setup code while no account exists (#70)."""
    if not settings.auth_required:
        return
    if not settings.session_secret:
        logger.warning("NAF_SESSION_SECRET is empty; sessions end when the service restarts")
    try:
        with SessionLocal() as session:
            if UserStore(session).count() == 0:
                setup_code()
    except Exception:  # startup must not depend on the database being ready
        logger.warning("could not check for an existing account", exc_info=True)


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="News aggregator with categorized feeds and on-demand audio reports",
    debug=settings.debug,
    lifespan=lifespan,
)

app.include_router(health.router, prefix=settings.api_prefix, tags=["health"])
app.include_router(feeds.router, prefix=settings.api_prefix, tags=["feeds"])
app.include_router(entries.router, prefix=settings.api_prefix, tags=["entries"])
app.include_router(classification.router, prefix=settings.api_prefix, tags=["classification"])
app.include_router(ingestion_runs.router, prefix=settings.api_prefix, tags=["ingestion"])
app.include_router(metrics.router, prefix=settings.api_prefix, tags=["metrics"])
app.include_router(maintenance.router, prefix=settings.api_prefix, tags=["maintenance"])
app.include_router(relations.router, prefix=settings.api_prefix, tags=["relations"])
app.include_router(reports.router, prefix=settings.api_prefix, tags=["reports"])
app.include_router(tasks.api_router, prefix=settings.api_prefix, tags=["tasks"])
app.include_router(alexa.router, tags=["alexa"])
app.include_router(auth.router, tags=["auth"])
app.include_router(ui.router, tags=["ui"])
app.include_router(tasks.router, tags=["ui"])
app.include_router(ui_reading.router, tags=["ui"])
app.include_router(ui_feeds.router, tags=["ui"])
app.add_middleware(AuthGuard)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Deployment liveness probe (unversioned so infra can call it directly)."""
    return {"status": "ok", "version": settings.app_version}
