import uuid
from typing import Literal

from pydantic import BaseModel, Field


class AskIn(BaseModel):
    target_type: Literal["source", "dataset"]
    target_id: uuid.UUID
    question: str = Field(min_length=1, max_length=4000)


class RuleOut(BaseModel):
    kind: str
    key: str
    title: str
    version: int


class AskOut(BaseModel):
    status: Literal["ok", "clarify", "refused", "error"]
    question: str
    target: dict = {}
    answer: str | None = None
    columns: list[str] | None = None
    rows: list[list] | None = None
    row_count: int | None = None
    truncated: bool = False
    warnings: list[str] = []
    sql_candidate: str | None = None
    sql_final: str | None = None
    chart: dict | None = None
    rules: list[RuleOut] = []
    assumptions: list[str] = []
    clarifying_question: str | None = None
    refusal_reason: str | None = None
    error: dict | None = None
    llm: dict = {}
    durations: dict = {}
