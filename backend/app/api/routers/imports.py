import datetime as dt
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import get_db
from app.models import DataSource, Dataset, DatasetUpload, User
from app.schemas.datasets import (
    ImportItemOut,
    ImportRunIn,
    ImportRunOut,
    LimitsOut,
    PreviewOut,
    SheetOut,
    UploadOut,
)
from app.services import tabular
from app.services.audit import log_event
from app.services.settings import get_setting

router = APIRouter(prefix="/api/imports", tags=["imports"])

CHUNK = 1024 * 1024
UPLOAD_TTL_HOURS = 24


def _limits(db: Session) -> dict:
    return {
        "max_file_mb": int(get_setting(db, "import_max_file_mb", 50)),
        "max_rows": int(get_setting(db, "import_max_rows", 200000)),
        "max_columns": int(get_setting(db, "import_max_columns", 100)),
        "max_sheets": int(get_setting(db, "import_max_sheets", 10)),
        "max_total_mb": int(get_setting(db, "import_max_total_mb", 1024)),
    }


def _upload_dir(upload_id: uuid.UUID) -> Path:
    return get_settings().data_dir / "uploads" / str(upload_id)


def _safe_filename(name: str) -> str:
    base = Path(name or "file").name
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in base)[:120]
    return cleaned or "file"


def _storage_used(db: Session) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(Dataset.parquet_size_bytes), 0))) or 0)


def _name_taken(db: Session, name: str) -> bool:
    low = name.lower()
    if db.scalar(select(func.count()).select_from(Dataset).where(func.lower(Dataset.name) == low)):
        return True
    if db.scalar(select(func.count()).select_from(DataSource).where(func.lower(DataSource.name) == low)):
        return True
    return False


def _upload_or_404(db: Session, upload_id: uuid.UUID, user: User) -> DatasetUpload:
    up = db.get(DatasetUpload, upload_id)
    if up is None:
        raise AppError("NOT_FOUND", "Загрузка не найдена", 404)
    if up.created_by != user.id and "admin" not in user.roles:
        raise AppError("FORBIDDEN", "Нет доступа к этой загрузке", 403)
    return up


@router.post("/upload", status_code=201, response_model=UploadOut)
def upload_file(
    file: UploadFile = File(...),
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    limits = _limits(db)
    filename = file.filename or "file"
    ext = Path(filename).suffix.lower()
    if ext not in (".csv", ".xlsx"):
        raise AppError("UNSUPPORTED_FORMAT", "Поддерживаются только файлы форматов .csv и .xlsx", 422)
    fmt = "csv" if ext == ".csv" else "xlsx"

    upload_id = uuid.uuid4()
    up_dir = _upload_dir(upload_id)
    up_dir.mkdir(parents=True, exist_ok=True)
    path = up_dir / _safe_filename(filename)
    max_bytes = limits["max_file_mb"] * 1024 * 1024
    size = 0
    try:
        with open(path, "wb") as out:
            while True:
                chunk = file.file.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise AppError("FILE_TOO_LARGE",
                                   f"Файл превышает лимит {limits['max_file_mb']} МБ", 413)
                out.write(chunk)
    except AppError:
        shutil.rmtree(up_dir, ignore_errors=True)
        raise
    finally:
        file.file.close()

    if size == 0:
        shutil.rmtree(up_dir, ignore_errors=True)
        raise AppError("EMPTY_FILE", "Файл пустой", 422)

    if _storage_used(db) + size > limits["max_total_mb"] * 1024 * 1024:
        shutil.rmtree(up_dir, ignore_errors=True)
        raise AppError("STORAGE_LIMIT_EXCEEDED",
                       f"Превышен суммарный лимит хранилища импортов {limits['max_total_mb']} МБ", 413)

    encoding: str | None = None
    delimiter: str | None = None
    sheets: list[dict] = []
    try:
        if fmt == "csv":
            encoding, delimiter = tabular.detect_csv_dialect(path)
            cols = tabular.first_row_columns(path, encoding, delimiter)
            if cols > limits["max_columns"]:
                raise AppError("COLUMN_LIMIT_EXCEEDED",
                               f"В файле {cols} столбцов — больше лимита {limits['max_columns']}", 422)
        else:
            sheets = tabular.list_sheets(path)
            if len(sheets) > limits["max_sheets"]:
                raise AppError("SHEET_LIMIT_EXCEEDED",
                               f"В файле {len(sheets)} листов — больше лимита {limits['max_sheets']}", 422)
    except tabular.TabularError as exc:
        shutil.rmtree(up_dir, ignore_errors=True)
        raise AppError(exc.code, exc.message, 422) from exc
    except AppError:
        shutil.rmtree(up_dir, ignore_errors=True)
        raise
    except (LookupError, UnicodeDecodeError) as exc:
        shutil.rmtree(up_dir, ignore_errors=True)
        raise AppError("ENCODING_ERROR", "Не удалось определить кодировку файла", 422) from exc

    up = DatasetUpload(
        id=upload_id, filename=filename, format=fmt, size_bytes=size, file_path=str(path),
        encoding=encoding, delimiter=delimiter, sheets=sheets, status="uploaded",
        created_by=actor.id,
        expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=UPLOAD_TTL_HOURS),
    )
    db.add(up)
    log_event(db, "dataset.uploaded", actor_user_id=actor.id,
              payload={"filename": filename, "format": fmt, "size_bytes": size})
    db.commit()
    return UploadOut(upload_id=upload_id, filename=filename, format=fmt, size_bytes=size,
                     encoding=encoding, delimiter=delimiter,
                     sheets=[SheetOut(**s) for s in sheets], limits=LimitsOut(**limits))


@router.get("/{upload_id}", response_model=UploadOut)
def get_upload(
    upload_id: uuid.UUID,
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    up = _upload_or_404(db, upload_id, actor)
    return UploadOut(upload_id=up.id, filename=up.filename, format=up.format,
                     size_bytes=up.size_bytes, encoding=up.encoding, delimiter=up.delimiter,
                     sheets=[SheetOut(**s) for s in (up.sheets or [])], limits=LimitsOut(**_limits(db)))


@router.get("/{upload_id}/preview", response_model=PreviewOut)
def preview_upload(
    upload_id: uuid.UUID,
    sheet: str | None = Query(default=None),
    encoding: str | None = Query(default=None),
    delimiter: str | None = Query(default=None, max_length=1),
    header: bool = Query(default=True),
    rows: int = Query(default=20, ge=1, le=200),
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    up = _upload_or_404(db, upload_id, actor)
    if up.status == "discarded":
        raise AppError("UPLOAD_DISCARDED", "Загрузка отменена", 409)
    if up.format == "csv":
        if encoding:
            up.encoding = encoding
        if delimiter:
            up.delimiter = delimiter
    try:
        result = tabular.preview(Path(up.file_path), up.format, sheet=sheet,
                                 encoding=up.encoding, delimiter=up.delimiter,
                                 header=header, rows_limit=rows)
    except tabular.TabularError as exc:
        raise AppError(exc.code, exc.message, 422) from exc
    except (LookupError, UnicodeDecodeError) as exc:
        raise AppError("ENCODING_ERROR", "Указанная кодировка не подходит для файла", 422) from exc
    db.commit()
    return PreviewOut(upload_id=up.id, format=up.format, sheet=result.sheet,
                      sheets=[SheetOut(**s) for s in result.sheets],
                      encoding=result.encoding, delimiter=result.delimiter, header=header,
                      columns=result.columns, rows=result.rows, total_rows=result.total_rows,
                      stats_sampled_rows=result.sampled_rows, warnings=result.warnings)


@router.post("/{upload_id}/import", response_model=ImportRunOut)
def run_import(
    upload_id: uuid.UUID,
    payload: ImportRunIn,
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    limits = _limits(db)
    up = _upload_or_404(db, upload_id, actor)
    if up.status == "discarded":
        raise AppError("UPLOAD_DISCARDED", "Загрузка отменена", 409)
    if up.format == "csv" and len(payload.datasets) > 1:
        raise AppError("VALIDATION_ERROR", "Для CSV указывается один набор данных", 422)
    if payload.encoding:
        up.encoding = payload.encoding
    if payload.delimiter:
        up.delimiter = payload.delimiter

    data_dir = get_settings().data_dir
    results: list[ImportItemOut] = []
    all_ok = True

    for spec in payload.datasets:
        name = spec.name.strip()
        sheet = spec.sheet if up.format == "xlsx" else None

        if _name_taken(db, name):
            all_ok = False
            results.append(ImportItemOut(
                sheet=sheet, name=name, status="error", error_code="DATASET_NAME_TAKEN",
                error_message="Набор или источник с таким названием уже существует"))
            continue

        ds_id = uuid.uuid4()
        ds_dir = data_dir / "imports" / str(ds_id)
        out_parquet = ds_dir / "data.parquet"
        out_errors = ds_dir / "errors.csv"

        try:
            res = tabular.import_table(
                Path(up.file_path), up.format, sheet=sheet, encoding=up.encoding,
                delimiter=up.delimiter, header=payload.header, column_specs=spec.columns,
                out_parquet=out_parquet, out_errors=out_errors,
                max_rows=limits["max_rows"], max_columns=limits["max_columns"],
            )
        except tabular.TabularError as exc:
            shutil.rmtree(ds_dir, ignore_errors=True)
            all_ok = False
            log_event(db, "dataset.import", actor_user_id=actor.id, outcome="failure",
                      error_code=exc.code, payload={"name": name, "sheet": sheet})
            results.append(ImportItemOut(sheet=sheet, name=name, status="error",
                                         error_code=exc.code, error_message=exc.message))
            continue
        except (LookupError, UnicodeDecodeError):
            shutil.rmtree(ds_dir, ignore_errors=True)
            all_ok = False
            results.append(ImportItemOut(sheet=sheet, name=name, status="error",
                                         error_code="ENCODING_ERROR",
                                         error_message="Указанная кодировка не подходит для файла"))
            continue

        if _storage_used(db) + res.parquet_size_bytes > limits["max_total_mb"] * 1024 * 1024:
            shutil.rmtree(ds_dir, ignore_errors=True)
            all_ok = False
            results.append(ImportItemOut(
                sheet=sheet, name=name, status="error", error_code="STORAGE_LIMIT_EXCEEDED",
                error_message=f"Превышен суммарный лимит хранилища импортов {limits['max_total_mb']} МБ"))
            continue

        dataset = Dataset(
            id=ds_id, name=name, description="", status="ready", file_format=up.format,
            original_filename=up.filename, sheet_name=sheet,
            row_count=res.rows_loaded, rejected_rows=res.rows_rejected,
            column_count=len(res.columns), size_bytes=up.size_bytes,
            parquet_size_bytes=res.parquet_size_bytes, columns=res.columns,
            warnings=res.warnings, has_error_report=res.has_error_report,
            parquet_path=str(out_parquet),
            error_report_path=str(out_errors) if res.has_error_report else None,
            owner_id=actor.id,
        )
        db.add(dataset)
        db.flush()
        log_event(db, "dataset.import", actor_user_id=actor.id,
                  payload={"dataset_id": str(dataset.id), "name": name, "sheet": sheet,
                           "rows": res.rows_loaded, "rejected": res.rows_rejected})
        results.append(ImportItemOut(
            sheet=sheet, name=name, status="ready", dataset_id=dataset.id,
            rows_loaded=res.rows_loaded, rows_rejected=res.rows_rejected,
            rows_skipped_empty=res.rows_skipped_empty, duplicates=res.duplicates,
            column_count=len(res.columns), warnings=res.warnings))

    if all_ok:
        up.status = "imported"
    db.commit()
    return ImportRunOut(upload_id=up.id, results=results)


@router.post("/{upload_id}/discard")
def discard_upload(
    upload_id: uuid.UUID,
    actor: User = Depends(require("import_datasets")),
    db: Session = Depends(get_db),
):
    up = _upload_or_404(db, upload_id, actor)
    if up.status == "uploaded":
        shutil.rmtree(_upload_dir(up.id), ignore_errors=True)
        up.status = "discarded"
    db.commit()
    return {"status": up.status}
