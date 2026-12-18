import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")


class SourceTestIn(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=5432, ge=1, le=65535)
    dbname: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1)
    ssl_mode: str = "prefer"
    ssl_root_cert: str | None = None
    connect_timeout: int = Field(default=10, ge=1, le=60)

    @field_validator("ssl_mode")
    @classmethod
    def _ssl(cls, v: str) -> str:
        if v not in SSL_MODES:
            raise ValueError(f"ssl_mode должен быть одним из: {', '.join(SSL_MODES)}")
        return v

    @field_validator("host", "dbname", "username")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Поле не может быть пустым")
        return v


class SourceCreateIn(SourceTestIn):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Название источника не может быть пустым")
        return v


class SourceUpdateIn(BaseModel):
    name: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    dbname: str | None = None
    username: str | None = None
    password: str | None = None
    ssl_mode: str | None = None
    ssl_root_cert: str | None = None
    connect_timeout: int | None = Field(default=None, ge=1, le=60)
    is_active: bool | None = None

    @field_validator("ssl_mode")
    @classmethod
    def _ssl(cls, v: str | None) -> str | None:
        if v is not None and v not in SSL_MODES:
            raise ValueError(f"ssl_mode должен быть одним из: {', '.join(SSL_MODES)}")
        return v


class CheckOut(BaseModel):
    ok: bool
    code: str
    message: str
    duration_ms: int
    diagnostics: str | None = None


class SourceAdminOut(BaseModel):
    id: uuid.UUID
    name: str
    host: str
    port: int
    dbname: str
    username: str
    ssl_mode: str
    ssl_root_cert: str | None
    connect_timeout: int
    is_active: bool
    created_at: datetime
    updated_at: datetime
    last_check_at: datetime | None
    last_check_ok: bool | None
    last_check_code: str | None
    last_check_message: str | None
    last_check_ms: int | None
    introspected_at: datetime | None
    objects_total: int = 0
    objects_enabled: int = 0


class SourcePublicOut(BaseModel):
    id: uuid.UUID
    name: str
    introspected_at: datetime | None
    objects_enabled: int


class ColumnOut(BaseModel):
    name: str
    ordinal: int
    data_type: str
    is_nullable: bool


class ForeignKeyOut(BaseModel):
    name: str
    columns: list[str]
    ref_schema: str
    ref_table: str
    ref_columns: list[str]


class SourceObjectOut(BaseModel):
    id: uuid.UUID
    schema_name: str
    object_name: str
    object_type: str
    is_enabled: bool
    removed: bool
    columns: list[ColumnOut]
    primary_key: list[str]
    foreign_keys: list[ForeignKeyOut]
    first_seen_at: datetime
    last_seen_at: datetime


class ObjectPatchIn(BaseModel):
    is_enabled: bool


class BulkObjectIn(BaseModel):
    schema_name: str | None = None
    object_ids: list[uuid.UUID] | None = None
    is_enabled: bool


class SchemaOut(BaseModel):
    schema_name: str
    objects_total: int
    objects_enabled: int


class ChangeOut(BaseModel):
    object: str
    fields: list[str]


class DiffOut(BaseModel):
    added: list[str]
    removed: list[str]
    changed: list[ChangeOut]
    total_objects: int
    introspected_at: datetime
    duration_ms: int
    kb_flagged: int = 0
