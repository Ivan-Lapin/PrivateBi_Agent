import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.services.tabular import TYPES


class ColumnSpecIn(BaseModel):
    source: str = Field(min_length=1)
    name: str | None = None
    type: str | None = None

    @field_validator("type")
    @classmethod
    def _type(cls, v: str | None) -> str | None:
        if v is not None and v not in TYPES:
            raise ValueError(f"Тип должен быть одним из: {', '.join(TYPES)}")
        return v


class DatasetSpecIn(BaseModel):
    sheet: str | None = None
    name: str = Field(min_length=1, max_length=200)
    columns: list[ColumnSpecIn] | None = None


class ImportRunIn(BaseModel):
    header: bool = True
    encoding: str | None = None
    delimiter: str | None = None
    datasets: list[DatasetSpecIn] = Field(min_length=1, max_length=50)


class SheetOut(BaseModel):
    name: str
    estimated_rows: int | None = None
    estimated_columns: int | None = None


class LimitsOut(BaseModel):
    max_file_mb: int
    max_rows: int
    max_columns: int
    max_sheets: int
    max_total_mb: int


class UploadOut(BaseModel):
    upload_id: uuid.UUID
    filename: str
    format: str
    size_bytes: int
    encoding: str | None = None
    delimiter: str | None = None
    sheets: list[SheetOut] = []
    limits: LimitsOut


class PreviewColumnOut(BaseModel):
    source_name: str
    name: str
    inferred_type: str
    null_count: int
    sample_values: list[str]


class PreviewOut(BaseModel):
    upload_id: uuid.UUID
    format: str
    sheet: str | None = None
    sheets: list[SheetOut] = []
    encoding: str | None = None
    delimiter: str | None = None
    header: bool
    columns: list[PreviewColumnOut]
    rows: list[list[str]]
    total_rows: int
    stats_sampled_rows: int
    warnings: list[str] = []


class DatasetColumnOut(BaseModel):
    name: str
    source_name: str = ""
    type: str
    ordinal: int = 0
    null_count: int = 0
    nullable: bool = False


class DatasetOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    status: str
    file_format: str
    original_filename: str
    sheet_name: str | None
    row_count: int
    rejected_rows: int
    column_count: int
    size_bytes: int
    owner_id: uuid.UUID | None
    owner_email: str | None = None
    owner_name: str | None = None
    created_at: datetime
    updated_at: datetime
    has_error_report: bool
    columns: list[DatasetColumnOut] = []
    warnings: list[str] = []


class DatasetPatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)


class ImportItemOut(BaseModel):
    sheet: str | None = None
    name: str
    status: str
    dataset_id: uuid.UUID | None = None
    rows_loaded: int = 0
    rows_rejected: int = 0
    rows_skipped_empty: int = 0
    duplicates: int = 0
    column_count: int = 0
    warnings: list[str] = []
    error_code: str | None = None
    error_message: str | None = None


class ImportRunOut(BaseModel):
    upload_id: uuid.UUID
    results: list[ImportItemOut]
