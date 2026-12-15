import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class KbEntryIn(BaseModel):
    kind: str
    key: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=255)
    status: str = "draft"
    data: dict = {}


class KbEntryPatchIn(BaseModel):
    title: str | None = None
    status: str | None = None
    data: dict | None = None
    needs_review: bool | None = None


class KbEntryOut(BaseModel):
    id: uuid.UUID
    kind: str
    key: str
    title: str
    status: str
    needs_review: bool
    data: dict
    version: int
    created_at: datetime
    updated_at: datetime
    updated_by_email: str | None = None


class KbRevisionOut(BaseModel):
    version: int
    action: str
    changed_at: datetime
    changed_by_email: str | None = None
    note: str = ""
    snapshot: dict = {}


class KbImportIn(BaseModel):
    format: str = "json"
    content: str = Field(min_length=1)


class KbImportPreviewOut(BaseModel):
    valid: bool
    schema_version: int
    errors: list[dict] = []
    added: list[dict] = []
    changed: list[dict] = []
    unchanged: int = 0


class KbImportOut(BaseModel):
    created: int
    updated: int
    unchanged: int
    schema_version: int
