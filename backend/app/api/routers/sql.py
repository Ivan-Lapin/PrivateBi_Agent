import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require
from app.core.errors import AppError
from app.db.session import get_db
from app.models import DataSource, Dataset, SourceObject, User
from app.services import sql_executor, sql_safety
from app.services.audit import log_event
from app.services.settings import get_setting

router = APIRouter(prefix="/api/sql", tags=["sql"])


class SqlIn(BaseModel):
    target_type: Literal["source", "dataset"]
    target_id: uuid.UUID
    sql: str = Field(min_length=1, max_length=20000)


class ValidateOut(BaseModel):
    sql: str
    root_type: str
    tables: list[str]
    limit: int


class RunOut(BaseModel):
    columns: list[str]
    rows: list[list]
    row_count: int
    truncated: bool
    duration_ms: int
    sql: str
    warnings: list[str]


def _limits(db: Session) -> sql_executor.SqlLimits:
    return sql_executor.SqlLimits(
        timeout_s=int(get_setting(db, "sql_timeout_seconds", 60)),
        max_rows=int(get_setting(db, "sql_max_rows", 10000)),
        max_result_mb=int(get_setting(db, "sql_max_result_mb", 20)),
        max_concurrency=int(get_setting(db, "sql_max_concurrency", 5)),
    )


def _extra_forbidden(db: Session) -> frozenset[str]:
    raw = get_setting(db, "sql_forbidden_functions", []) or []
    return frozenset(str(x).strip().lower() for x in raw if str(x).strip())


def _resolve_target(db: Session, payload: SqlIn) -> tuple[str, DataSource | Dataset, set[str], str]:
    if payload.target_type == "source":
        ds = db.get(DataSource, payload.target_id)
        if ds is None:
            raise AppError("NOT_FOUND", "Источник данных не найден", 404)
        rows = db.scalars(
            select(SourceObject).where(
                SourceObject.datasource_id == ds.id,
                SourceObject.removed_at.is_(None),
                SourceObject.is_enabled.is_(True),
            )
        ).all()
        allowed = {f"{o.schema_name}.{o.object_name}".lower() for o in rows}
        if not allowed:
            raise AppError("SQL_NO_ALLOWED_OBJECTS", "Для источника не выбрано ни одного разрешённого объекта", 409)
        return "pg", ds, allowed, "postgres"

    ds = db.get(Dataset, payload.target_id)
    if ds is None:
        raise AppError("NOT_FOUND", "Набор данных не найден", 404)
    if ds.status != "ready":
        raise AppError("DATASET_NOT_READY", "Набор данных не готов", 409)
    slug = sql_executor.dataset_table_name(ds).lower()
    return "duckdb", ds, {slug, f"main.{slug}"}, "duckdb"


@router.post("/validate", response_model=ValidateOut)
def validate_sql(payload: SqlIn, _: User = Depends(require("edit_sql")), db: Session = Depends(get_db)):
    _, _, allowed, dialect = _resolve_target(db, payload)
    lim = _limits(db)
    try:
        v = sql_safety.validate_sql(payload.sql, dialect=dialect, allowed_tables=allowed,
                                    max_rows=lim.max_rows, extra_forbidden=_extra_forbidden(db))
    except sql_safety.SqlSafetyError as exc:
        raise AppError(exc.code, exc.message, 422) from exc
    return ValidateOut(sql=v.final_sql, root_type=v.root_type, tables=v.tables, limit=v.limit)


@router.post("/run", response_model=RunOut)
def run_sql(payload: SqlIn, actor: User = Depends(require("edit_sql")), db: Session = Depends(get_db)):
    kind, obj, allowed, dialect = _resolve_target(db, payload)
    lim = _limits(db)
    source_id = obj.id if kind == "pg" else None

    try:
        v = sql_safety.validate_sql(payload.sql, dialect=dialect, allowed_tables=allowed,
                                    max_rows=lim.max_rows, extra_forbidden=_extra_forbidden(db))
    except sql_safety.SqlSafetyError as exc:
        log_event(db, "sql.run", actor_user_id=actor.id, outcome="failure", error_code=exc.code,
                  source_id=source_id,
                  payload={"stage": "validate", "target_type": payload.target_type,
                           "target_id": str(obj.id), "sql": payload.sql[:4000]})
        db.commit()
        raise AppError(exc.code, exc.message, 422) from exc

    try:
        res = sql_executor.execute_sql(kind, obj, v.final_sql, lim)
    except AppError as exc:
        log_event(db, "sql.run", actor_user_id=actor.id, outcome="failure", error_code=exc.code,
                  source_id=source_id,
                  payload={"stage": "execute", "target_type": payload.target_type,
                           "target_id": str(obj.id), "sql": v.final_sql[:4000]})
        db.commit()
        raise

    log_event(db, "sql.run", actor_user_id=actor.id, duration_ms=res.duration_ms,
              source_id=source_id,
              payload={"stage": "execute", "target_type": payload.target_type,
                       "target_id": str(obj.id), "sql": res.sql[:4000],
                       "rows": res.row_count, "truncated": res.truncated})
    db.commit()
    return RunOut(columns=res.columns, rows=res.rows, row_count=res.row_count,
                  truncated=res.truncated, duration_ms=res.duration_ms,
                  sql=res.sql, warnings=res.warnings)
