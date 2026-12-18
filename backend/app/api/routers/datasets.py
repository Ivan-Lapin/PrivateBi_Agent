import shutil
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, permissions_of, require
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import get_db
from app.models import DataSource, Dataset, User
from app.schemas.datasets import DatasetOut, DatasetPatchIn
from app.services.audit import log_event

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


def _dataset_or_404(db: Session, dataset_id: uuid.UUID) -> Dataset:
    ds = db.get(Dataset, dataset_id)
    if ds is None:
        raise AppError("NOT_FOUND", "Набор данных не найден", 404)
    return ds


def _owner(db: Session, user_id: uuid.UUID | None) -> User | None:
    return db.get(User, user_id) if user_id else None


def _to_out(ds: Dataset, owner: User | None) -> DatasetOut:
    return DatasetOut(
        id=ds.id, name=ds.name, description=ds.description or "", status=ds.status,
        file_format=ds.file_format, original_filename=ds.original_filename,
        sheet_name=ds.sheet_name, row_count=ds.row_count, rejected_rows=ds.rejected_rows,
        column_count=ds.column_count, size_bytes=ds.size_bytes,
        owner_id=ds.owner_id,
        owner_email=owner.email if owner else None,
        owner_name=owner.full_name if owner else None,
        created_at=ds.created_at, updated_at=ds.updated_at,
        has_error_report=ds.has_error_report,
        columns=ds.columns or [], warnings=ds.warnings or [],
    )


def _ensure_owner_or_admin(actor: User, ds: Dataset) -> None:
    if "admin" in actor.roles or ds.owner_id == actor.id:
        return
    raise AppError("FORBIDDEN", "Действие доступно только владельцу набора или администратору", 403)


def _json_safe(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _parquet_sample(path: Path, limit: int) -> tuple[list[str], list[list]]:
    import duckdb

    con = duckdb.connect()
    try:
        escaped = str(path).replace("'", "''")
        cur = con.execute(f"SELECT * FROM read_parquet('{escaped}') LIMIT {int(limit)}")
        columns = [d[0] for d in cur.description]
        rows = [[_json_safe(v) for v in row] for row in cur.fetchall()]
        return columns, rows
    finally:
        con.close()


@router.get("", response_model=list[DatasetOut])
def list_datasets(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    can_manage = "import_datasets" in permissions_of(user, db)
    stmt = select(Dataset).order_by(Dataset.created_at.desc(), Dataset.name)
    if not can_manage:
        stmt = stmt.where(Dataset.status == "ready")
    rows = db.scalars(stmt).all()
    owner_ids = {r.owner_id for r in rows if r.owner_id}
    owners: dict[uuid.UUID, User] = {}
    if owner_ids:
        for owner in db.scalars(select(User).where(User.id.in_(owner_ids))).all():
            owners[owner.id] = owner
    return [_to_out(r, owners.get(r.owner_id)) for r in rows]


@router.get("/{dataset_id}", response_model=DatasetOut)
def get_dataset(
    dataset_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ds = _dataset_or_404(db, dataset_id)
    if ds.status != "ready" and "import_datasets" not in permissions_of(user, db):
        raise AppError("NOT_FOUND", "Набор данных не найден", 404)
    return _to_out(ds, _owner(db, ds.owner_id))


@router.patch("/{dataset_id}", response_model=DatasetOut)
def patch_dataset(
    dataset_id: uuid.UUID,
    payload: DatasetPatchIn,
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    ds = _dataset_or_404(db, dataset_id)
    _ensure_owner_or_admin(actor, ds)
    if payload.name is not None:
        new_name = payload.name.strip()
        if not new_name:
            raise AppError("VALIDATION_ERROR", "Название не может быть пустым", 422)
        clash = db.scalar(select(Dataset).where(
            func.lower(Dataset.name) == new_name.lower(), Dataset.id != ds.id))
        src_clash = db.scalar(select(DataSource).where(func.lower(DataSource.name) == new_name.lower()))
        if clash or src_clash:
            raise AppError("DATASET_NAME_TAKEN", "Набор или источник с таким названием уже существует", 409)
        ds.name = new_name
    if payload.description is not None:
        ds.description = payload.description.strip()[:500]
    log_event(db, "dataset.updated", actor_user_id=actor.id, payload={"dataset_id": str(ds.id)})
    db.commit()
    db.refresh(ds)
    return _to_out(ds, _owner(db, ds.owner_id))


@router.delete("/{dataset_id}")
def delete_dataset(
    dataset_id: uuid.UUID,
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    ds = _dataset_or_404(db, dataset_id)
    _ensure_owner_or_admin(actor, ds)
    ds_dir = get_settings().data_dir / "imports" / str(ds.id)
    log_event(db, "dataset.deleted", actor_user_id=actor.id,
              payload={"dataset_id": str(ds.id), "name": ds.name})
    db.delete(ds)
    db.commit()
    shutil.rmtree(ds_dir, ignore_errors=True)
    return {"status": "deleted"}


@router.get("/{dataset_id}/sample")
def dataset_sample(
    dataset_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ds = _dataset_or_404(db, dataset_id)
    if ds.status != "ready":
        raise AppError("DATASET_NOT_READY", "Набор данных не готов", 409)
    if not Path(ds.parquet_path).exists():
        raise AppError("DATASET_FILE_MISSING", "Файл данных набора не найден", 410)
    columns, rows = _parquet_sample(Path(ds.parquet_path), limit)
    return {"columns": columns, "rows": rows, "limit": limit}


@router.get("/{dataset_id}/error-report")
def error_report(
    dataset_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ds = _dataset_or_404(db, dataset_id)
    if not ds.has_error_report or not ds.error_report_path or not Path(ds.error_report_path).exists():
        raise AppError("NO_ERROR_REPORT", "У набора данных нет отчёта об ошибках", 404)
    return FileResponse(ds.error_report_path, media_type="text/csv; charset=utf-8",
                        filename=f"{ds.name}_errors.csv")
