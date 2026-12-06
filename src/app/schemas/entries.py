"""Request bodies of the entry API."""

from typing import Literal

from pydantic import BaseModel, Field


class EntryUpdateRequest(BaseModel):
    """Change the read status, the star, or both, of one entry."""

    status: Literal["read", "unread"] | None = Field(default=None, description="New read status")
    starred: bool | None = Field(default=None, description="Whether the entry is starred")


class MarkAllReadRequest(BaseModel):
    """Scope of a mark-all-as-read; a feed wins over a category, neither means the account."""

    feed_id: int | None = Field(default=None, ge=1, description="Feed whose entries are marked read")
    category_id: int | None = Field(default=None, ge=1, description="Category whose entries are marked read")
