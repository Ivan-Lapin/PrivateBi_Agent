import datetime as dt
import time
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, permissions_of, require
from app.core.errors import AppError
from app.core.security import decrypt_secret, encrypt_secret
from app.db.session import get_db
from app.models import DataSource, SourceObject, User
from app.schemas.sources import (
    BulkObjectIn,
    CheckOut,
    DiffOut,
    ObjectPatchIn,
    SchemaOut,
    SourceAdminOut,
    SourceCreateIn,
    SourceObjectOut,
    SourcePublicOut,
    SourceTestIn,
    SourceUpdateIn,
)
from app.services import pg_introspect
from app.services import kb as kb_service
from app.services.audit import log_event

router = APIRouter(prefix="/api/sources", tags=["sources"])


def _source_or_404(db: Session, source_id: uuid.UUID) -> DataSource:
    ds = db.get(DataSource, source_id)
    if ds is None:
        raise AppError("NOT_FOUND", "Источник данных не найден", 404)
    return ds


def _conn_params(ds: DataSource) -> dict:
    try:
        password = decrypt_secret(ds.password_enc)
    except ValueError as exc:
        raise AppError(
            "SECRET_DECRYPT_FAILED",
            "Не удалось расшифровать пароль источника: проверьте, что PBI_SECRET_KEY не менялся",
            500,
        ) from exc
    return dict(
        host=ds.host, port=ds.port, dbname=ds.dbname, username=ds.username, password=password,
        ssl_mode=ds.ssl_mode, ssl_root_cert=ds.ssl_root_cert, connect_timeout=ds.connect_timeout,
    )


def _counts(db: Session, source_id: uuid.UUID) -> tuple[int, int]:
    base = (SourceObject.datasource_id == source_id, SourceObject.removed_at.is_(None))
    total = db.scalar(select(func.count()).select_from(SourceObject).where(*base)) or 0
    enabled = db.scalar(
        select(func.count()).select_from(SourceObject).where(*base, SourceObject.is_enabled.is_(True))
    ) or 0
    return total, enabled


def _apply_check(ds: DataSource, res: pg_introspect.CheckResult) -> None:
    ds.last_check_at = dt.datetime.now(dt.timezone.utc)
    ds.last_check_ok = res.ok
    ds.last_check_code = res.code
    ds.last_check_message = (res.message or "")[:500]
    ds.last_check_ms = res.duration_ms


def _admin_out(ds: DataSource, total: int, enabled: int) -> SourceAdminOut:
    return SourceAdminOut(
        id=ds.id, name=ds.name, host=ds.host, port=ds.port, dbname=ds.dbname,
        username=ds.username, ssl_mode=ds.ssl_mode, ssl_root_cert=ds.ssl_root_cert,
        connect_timeout=ds.connect_timeout, is_active=ds.is_active,
        created_at=ds.created_at, updated_at=ds.updated_at,
        last_check_at=ds.last_check_at, last_check_ok=ds.last_check_ok,
        last_check_code=ds.last_check_code, last_check_message=ds.last_check_message,
        last_check_ms=ds.last_check_ms, introspected_at=ds.introspected_at,
        objects_total=total, objects_enabled=enabled,
    )


def _object_out(row: SourceObject) -> SourceObjectOut:
    return SourceObjectOut(
        id=row.id, schema_name=row.schema_name, object_name=row.object_name,
        object_type=row.object_type, is_enabled=row.is_enabled,
        removed=row.removed_at is not None,
        columns=row.columns or [], primary_key=row.primary_key or [],
        foreign_keys=row.foreign_keys or [],
        first_seen_at=row.first_seen_at, last_seen_at=row.last_seen_at,
    )


# ---- проверка подключения без сохранения -----------------------------------

@router.post("/test", response_model=CheckOut)
def test_connection(
    payload: SourceTestIn,
    _: User = Depends(require("manage_sources")),
):
    res = pg_introspect.check_connection(**payload.model_dump())
    return CheckOut(ok=res.ok, code=res.code, message=res.message,
                    duration_ms=res.duration_ms, diagnostics=res.diagnostics or None)


# ---- CRUD источников --------------------------------------------------------

@router.get("")
def list_sources(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    is_admin = "manage_sources" in permissions_of(user, db)
    rows = db.scalars(select(DataSource).order_by(DataSource.name)).all()
    out = []
    for ds in rows:
        total, enabled = _counts(db, ds.id)
        if is_admin:
            out.append(_admin_out(ds, total, enabled).model_dump(mode="json"))
        elif ds.is_active and ds.introspected_at is not None and enabled > 0:
            out.append(SourcePublicOut(
                id=ds.id, name=ds.name, introspected_at=ds.introspected_at, objects_enabled=enabled,
            ).model_dump(mode="json"))
    return out


@router.post("", status_code=201)
def create_source(
    payload: SourceCreateIn,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    if db.scalar(select(DataSource).where(func.lower(DataSource.name) == payload.name.lower())):
        raise AppError("SOURCE_NAME_TAKEN", "Источник с таким названием уже существует", 409)

    ds = DataSource(
        name=payload.name, host=payload.host, port=payload.port, dbname=payload.dbname,
        username=payload.username, password_enc=encrypt_secret(payload.password),
        ssl_mode=payload.ssl_mode, ssl_root_cert=payload.ssl_root_cert,
        connect_timeout=payload.connect_timeout, created_by=actor.id,
    )
    db.add(ds)
    db.flush()

    res = pg_introspect.check_connection(**payload.model_dump(exclude={"name"}))
    _apply_check(ds, res)

    log_event(db, "source.created", actor_user_id=actor.id, source_id=ds.id,
              payload={"name": ds.name, "host": ds.host, "dbname": ds.dbname, "user": ds.username})
    db.commit()
    db.refresh(ds)
    return _admin_out(ds, 0, 0)


@router.get("/{source_id}", response_model=SourceAdminOut)
def get_source(
    source_id: uuid.UUID,
    _: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    total, enabled = _counts(db, ds.id)
    return _admin_out(ds, total, enabled)


@router.patch("/{source_id}", response_model=SourceAdminOut)
def update_source(
    source_id: uuid.UUID,
    payload: SourceUpdateIn,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    data = payload.model_dump(exclude_unset=True)

    if "name" in data and data["name"]:
        data["name"] = data["name"].strip()
        clash = db.scalar(select(DataSource).where(
            func.lower(DataSource.name) == data["name"].lower(), DataSource.id != ds.id))
        if clash:
            raise AppError("SOURCE_NAME_TAKEN", "Источник с таким названием уже существует", 409)

    password = data.pop("password", None)
    if password:
        ds.password_enc = encrypt_secret(password)

    for field in ("name", "host", "port", "dbname", "username", "ssl_mode",
                  "ssl_root_cert", "connect_timeout", "is_active"):
        if field in data and data[field] is not None:
            setattr(ds, field, data[field])

    log_event(db, "source.updated", actor_user_id=actor.id, source_id=ds.id,
              payload={"name": ds.name, "fields": sorted(data.keys())})
    db.commit()
    db.refresh(ds)
    total, enabled = _counts(db, ds.id)
    return _admin_out(ds, total, enabled)


@router.delete("/{source_id}")
def delete_source(
    source_id: uuid.UUID,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    log_event(db, "source.deleted", actor_user_id=actor.id, source_id=ds.id, payload={"name": ds.name})
    db.delete(ds)  # объекты удаляются каскадом
    db.commit()
    return {"status": "deleted"}


@router.post("/{source_id}/test", response_model=CheckOut)
def test_saved_source(
    source_id: uuid.UUID,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    res = pg_introspect.check_connection(**_conn_params(ds))
    _apply_check(ds, res)
    log_event(db, "source.checked", actor_user_id=actor.id, source_id=ds.id,
              outcome="success" if res.ok else "failure",
              error_code=None if res.ok else res.code, duration_ms=res.duration_ms)
    db.commit()
    return CheckOut(ok=res.ok, code=res.code, message=res.message,
                    duration_ms=res.duration_ms, diagnostics=res.diagnostics or None)


# ---- «Обновить схему» -------------------------------------------------------

@router.post("/{source_id}/introspect", response_model=DiffOut)
def introspect_source(
    source_id: uuid.UUID,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    started = time.perf_counter()
    try:
        objects = pg_introspect.introspect_objects(**_conn_params(ds))
    except Exception as exc:  # noqa: BLE001
        ms = int((time.perf_counter() - started) * 1000)
        code, message, diag = pg_introspect.classify_error(exc)
        _apply_check(ds, pg_introspect.CheckResult(False, code, message, ms, diag))
        log_event(db, "source.introspect", actor_user_id=actor.id, source_id=ds.id,
                  outcome="failure", error_code=code, duration_ms=ms, payload={"name": ds.name})
        db.commit()
        raise AppError(code, message, 502)

    now = dt.datetime.now(dt.timezone.utc)
    existing = {
        (o.schema_name, o.object_name): o
        for o in db.scalars(select(SourceObject).where(SourceObject.datasource_id == ds.id)).all()
    }
    added: list[str] = []
    changed: list[dict] = []
    removed: list[str] = []
    seen: set[tuple[str, str]] = set()

    for item in objects:
        key = (item["schema_name"], item["object_name"])
        seen.add(key)
        fq = f"{key[0]}.{key[1]}"
        row = existing.get(key)

        if row is None or row.removed_at is not None:
            if row is None:
                row = SourceObject(datasource_id=ds.id, schema_name=key[0], object_name=key[1])
                db.add(row)
            row.object_type = item["object_type"]
            row.columns = item["columns"]
            row.primary_key = item["primary_key"]
            row.foreign_keys = item["foreign_keys"]
            row.is_enabled = False
            row.first_seen_at = now
            row.last_seen_at = now
            row.removed_at = None
            added.append(fq)
            continue

        fields: list[str] = []
        if row.object_type != item["object_type"]:
            fields.append("object_type")
            row.object_type = item["object_type"]
        if row.columns != item["columns"]:
            fields.append("columns")
            row.columns = item["columns"]
        if row.primary_key != item["primary_key"]:
            fields.append("primary_key")
            row.primary_key = item["primary_key"]
        if row.foreign_keys != item["foreign_keys"]:
            fields.append("foreign_keys")
            row.foreign_keys = item["foreign_keys"]
        row.last_seen_at = now
        if fields:
            changed.append({"object": fq, "fields": fields})

    for key, row in existing.items():
        if key not in seen and row.removed_at is None:
            row.removed_at = now
            row.is_enabled = False  # удалённый объект исключается из аналитики
            removed.append(f"{key[0]}.{key[1]}")

    flagged = kb_service.mark_needs_review(
        db, removed + [c["object"] for c in changed if "columns" in c["fields"]]
    )
    ms = int((time.perf_counter() - started) * 1000)
    ds.introspected_at = now
    _apply_check(ds, pg_introspect.CheckResult(
        True, "SOURCE_OK",
        f"Схема обновлена: объектов {len(objects)}, добавлено {len(added)}, "
        f"удалено {len(removed)}, изменено {len(changed)}",
        ms,
    ))
    log_event(db, "source.introspect", actor_user_id=actor.id, source_id=ds.id, duration_ms=ms,
              payload={"name": ds.name, "objects_total": len(objects),
                       "added": len(added), "removed": len(removed), "changed": len(changed)})
    db.commit()

    return DiffOut(added=added, removed=removed, changed=changed,
                   total_objects=len(objects), introspected_at=now, duration_ms=ms,
                   kb_flagged=flagged)


# ---- объекты схемы и allowlist ---------------------------------------------

@router.get("/{source_id}/objects", response_model=list[SourceObjectOut])
def list_objects(
    source_id: uuid.UUID,
    schema: str | None = Query(default=None, alias="schema"),
    object_type: str | None = Query(default=None),
    enabled: bool | None = Query(default=None),
    include_removed: bool = Query(default=False),
    _: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    stmt = select(SourceObject).where(SourceObject.datasource_id == ds.id)
    if not include_removed:
        stmt = stmt.where(SourceObject.removed_at.is_(None))
    if schema:
        stmt = stmt.where(SourceObject.schema_name == schema)
    if object_type:
        stmt = stmt.where(SourceObject.object_type == object_type)
    if enabled is not None:
        stmt = stmt.where(SourceObject.is_enabled.is_(enabled))
    rows = db.scalars(stmt.order_by(SourceObject.schema_name, SourceObject.object_name)).all()
    return [_object_out(r) for r in rows]


@router.patch("/{source_id}/objects/{object_id}", response_model=SourceObjectOut)
def patch_object(
    source_id: uuid.UUID,
    object_id: uuid.UUID,
    payload: ObjectPatchIn,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    row = db.get(SourceObject, object_id)
    if row is None or row.datasource_id != ds.id:
        raise AppError("NOT_FOUND", "Объект не найден у этого источника", 404)
    if row.removed_at is not None:
        raise AppError("OBJECT_REMOVED", "Объект отсутствует в текущей схеме источника — обновите схему", 409)
    row.is_enabled = payload.is_enabled
    log_event(db, "source.object_toggled", actor_user_id=actor.id, source_id=ds.id,
              payload={"object": f"{row.schema_name}.{row.object_name}", "is_enabled": row.is_enabled})
    db.commit()
    db.refresh(row)
    return _object_out(row)


@router.post("/{source_id}/objects/bulk")
def bulk_toggle_objects(
    source_id: uuid.UUID,
    payload: BulkObjectIn,
    actor: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    if not payload.schema_name and not payload.object_ids:
        raise AppError("VALIDATION_ERROR", "Укажите schema_name или object_ids", 422)
    stmt = select(SourceObject).where(
        SourceObject.datasource_id == ds.id, SourceObject.removed_at.is_(None))
    if payload.schema_name:
        stmt = stmt.where(SourceObject.schema_name == payload.schema_name)
    if payload.object_ids:
        stmt = stmt.where(SourceObject.id.in_(payload.object_ids))
    rows = db.scalars(stmt).all()
    for r in rows:
        r.is_enabled = payload.is_enabled
    log_event(db, "source.objects_bulk_toggled", actor_user_id=actor.id, source_id=ds.id,
              payload={"schema_name": payload.schema_name, "objects": len(rows),
                       "is_enabled": payload.is_enabled})
    db.commit()
    return {"updated": len(rows), "is_enabled": payload.is_enabled}


@router.get("/{source_id}/schemas", response_model=list[SchemaOut])
def list_schemas(
    source_id: uuid.UUID,
    _: User = Depends(require("manage_sources")),
    db: Session = Depends(get_db),
):
    ds = _source_or_404(db, source_id)
    rows = db.execute(
        select(
            SourceObject.schema_name,
            func.count(SourceObject.id),
            func.coalesce(func.sum(case((SourceObject.is_enabled.is_(True), 1), else_=0)), 0),
        )
        .where(SourceObject.datasource_id == ds.id, SourceObject.removed_at.is_(None))
        .group_by(SourceObject.schema_name)
        .order_by(SourceObject.schema_name)
    ).all()
    return [SchemaOut(schema_name=r[0], objects_total=int(r[1]), objects_enabled=int(r[2])) for r in rows]
