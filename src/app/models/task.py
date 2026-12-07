"""Background tasks: report generation and audio synthesis outside the request (#67)."""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from app.db.base import Base


class BackgroundTask(Base):
    """One long operation a user started; its state survives the request that started it.

    ``status`` moves queued -> running -> done or failed. ``report_id`` is the
    edition the task produced (report) or voices (audio); ``error`` is a Spanish
    message safe to show, never the provider's raw answer.
    """

    __tablename__ = "background_tasks"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False, default="queued", index=True)
    report_id = Column(Integer, nullable=True, index=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
