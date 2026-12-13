"""Follow a background task: the waiting page and the API state (#67)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.core.config import settings as app_settings
from app.db.session import get_session
from app.routers.ui_support import render
from app.schemas.errors import error_body
from app.services.tasks import TaskStore, task_view

router = APIRouter()
api_router = APIRouter()
SessionDep = Annotated[Session, Depends(get_session)]
WAITING = {"report": "Generating the report", "audio": "Generating the audio"}


@router.get("/tasks/{task_id}", response_model=None)
async def task_page(task_id: int, request: Request, session: SessionDep) -> Response:
    """Show a running task, or send the user to its result once it is done.

    The page reloads itself on the configured cadence, so it needs no script.
    A failed task names what failed and links back to where it can be retried.
    """
    task = TaskStore(session).get(task_id)
    if task is None:
        return render(
            request, "error.html", {"title": "Task not found", "message": "That task does not exist."}, status_code=404
        )
    if task.status == "done" and task.report_id is not None:
        notice = "?notice=audio" if task.kind == "audio" else ""
        return RedirectResponse(f"/reports/{task.report_id}{notice}", status_code=303)
    back = f"/reports/{task.report_id}" if task.kind == "audio" and task.report_id else "/"
    context: dict[str, Any] = {
        "task": task,
        "waiting": WAITING.get(str(task.kind), "Processing"),
        "refresh": app_settings.task_refresh_seconds,
        "back": back,
    }
    return render(request, "task.html", context)


@api_router.get("/tasks/{task_id}")
async def task_state(task_id: Annotated[int, Path(ge=1)], session: SessionDep) -> dict[str, Any]:
    """Return the state of one background task."""
    task = TaskStore(session).get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=error_body("TASK_NOT_FOUND", f"no task {task_id}"))
    return {"data": task_view(task)}
