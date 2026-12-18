import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ChatCreateIn(BaseModel):
    target_type: Literal["source", "dataset"]
    target_id: uuid.UUID
    title: str | None = Field(default=None, max_length=200)


class ChatPatchIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class RuleOut(BaseModel):
    kind: str
    key: str
    title: str
    version: int


class MessageOut(BaseModel):
    id: uuid.UUID
    seq: int
    question: str
    status: str
    answer: str | None = None
    columns: list[str] | None = None
    rows: list[list] | None = None
    row_count: int | None = None
    truncated: bool = False
    warnings: list[str] = []
    sql_candidate: str | None = None
    sql_user: str | None = None
    sql_final: str | None = None
    sql_source: str | None = None
    chart: dict | None = None
    rules: list[RuleOut] = []
    assumptions: list[str] = []
    clarifying_question: str | None = None
    refusal_reason: str | None = None
    error: dict | None = None
    llm: dict = {}
    durations: dict = {}
    meta: dict = {}
    created_at: datetime


class ChatSummaryOut(BaseModel):
    id: uuid.UUID
    title: str
    target_type: str
    target_id: uuid.UUID
    target_name: str
    target_available: bool
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime
    message_count: int


class ChatDetailOut(ChatSummaryOut):
    messages: list[MessageOut] = []


class MessageQuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class MessageSqlIn(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
