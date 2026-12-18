import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require
from app.core.errors import AppError
from app.db.session import get_db
from app.models import KbEntry, KbRevision, User
from app.schemas.kb import (KbEntryIn, KbEntryOut, KbEntryPatchIn, KbImportIn, KbImportOut,
                            KbImportPreviewOut, KbRevisionOut)
from app.services import kb as kb_service
from app.services.audit import log_event

router = APIRouter(prefix="/api/kb", tags=["kb"])


def _get_or_404(db: Session, entry_id: uuid.UUID) -> KbEntry:
    e = db.get(KbEntry, entry_id)
    if e is None:
        raise AppError("NOT_FOUND", "Запись базы знаний не найдена", 404)
    return e


def _out(e: KbEntry, email: str | None = None) -> KbEntryOut:
    return KbEntryOut(id=e.id, kind=e.kind, key=e.key, title=e.title, status=e.status,
                      needs_review=e.needs_review, data=e.data or {}, version=e.version,
                      created_at=e.created_at, updated_at=e.updated_at, updated_by_email=email)


def _emails(db: Session, ids: set) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u.email for u in db.scalars(select(User).where(User.id.in_(ids))).all()}


def _run_import(db: Session, payload: KbImportIn, actor: User, apply: bool):
    try:
        doc = kb_service.parse_document(payload.content, payload.format)
    except kb_service.ImportError as exc:
        raise AppError(exc.code, exc.message, 422) from exc
    entries, errors = kb_service.validate_document(db, doc)
    if not apply:
        diff = kb_service.build_diff(db, entries)
        return KbImportPreviewOut(valid=not errors, schema_version=kb_service.SCHEMA_VERSION,
                                  errors=errors, added=diff["added"], changed=diff["changed"],
                                  unchanged=diff["unchanged"])
    if errors:
        raise AppError("IMPORT_VALIDATION_FAILED",
                       f"Импорт отклонён: ошибок {len(errors)}. Изменения не применены.", 422,
                       details=errors)
    res = kb_service.apply_entries(db, entries, actor.id)
    log_event(db, "kb.imported", actor_user_id=actor.id, payload=res)
    db.commit()
    return KbImportOut(schema_version=kb_service.SCHEMA_VERSION, **res)


@router.get("", response_model=list[KbEntryOut])
def list_entries(
    kind: str | None = None, status: str | None = None, q: str | None = None,
    needs_review: bool | None = None,
    _: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    stmt = select(KbEntry)
    if kind:
        stmt = stmt.where(KbEntry.kind == kind)
    if status:
        stmt = stmt.where(KbEntry.status == status)
    if needs_review is not None:
        stmt = stmt.where(KbEntry.needs_review.is_(needs_review))
    if q and q.strip():
        pat = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(KbEntry.title).like(pat),
                              func.lower(KbEntry.key).like(pat),
                              func.lower(cast(KbEntry.data, String)).like(pat)))
    rows = db.scalars(stmt.order_by(KbEntry.kind, KbEntry.key)).all()
    emails = _emails(db, {r.updated_by for r in rows})
    return [_out(r, emails.get(r.updated_by)) for r in rows]


@router.post("", response_model=KbEntryOut, status_code=201)
def create_entry(
    payload: KbEntryIn,
    actor: User = Depends(require("manage_knowledge")),
    db: Session = Depends(get_db),
):
    if payload.kind not in kb_service.KINDS:
        raise AppError("VALIDATION_ERROR", f"Неизвестный тип сущности: {payload.kind}", 422)
    if payload.status not in kb_service.STATUSES:
        raise AppError("VALIDATION_ERROR", f"Статус должен быть одним из: {', '.join(kb_service.STATUSES)}", 422)
    if not kb_service.KEY_RE.match(payload.key):
        raise AppError("VALIDATION_ERROR", "Ключ: строчные латинские буквы, цифры и «_», до 128 символов", 422)
    if db.scalar(select(KbEntry.id).where(KbEntry.kind == payload.kind, KbEntry.key == payload.key)):
        raise AppError("KB_ENTRY_EXISTS", "Запись с таким типом и ключом уже существует", 409)
    data, errors = kb_service.validate_data(payload.kind, payload.data)
    if errors:
        raise AppError("VALIDATION_ERROR", "Ошибка валидации: " + "; ".join(errors), 422, details=errors)
    ref_errors = kb_service.validate_refs(db, kb_service.collect_refs(data), {(payload.kind, payload.key)})
    if ref_errors:
        raise AppError("KB_REF_NOT_FOUND", "; ".join(ref_errors), 422, details=ref_errors)

    entry = KbEntry(kind=payload.kind, key=payload.key, title=payload.title.strip(),
                    status=payload.status, data=data, created_by=actor.id, updated_by=actor.id)
    db.add(entry)
    db.flush()
    kb_service.record_revision(db, entry, "created", actor.id)
    log_event(db, "kb.created", actor_user_id=actor.id, payload={"kind": entry.kind, "key": entry.key})
    db.commit()
    db.refresh(entry)
    return _out(entry, actor.email)


@router.get("/export")
def export_kb(
    format: str = Query(default="json", pattern="^(json|yaml)$"),
    _: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    doc = kb_service.export_document(db)
    body, media = kb_service.dump_document(doc, format)
    ext = "yaml" if format == "yaml" else "json"
    return Response(content=body, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="privatebi_kb.{ext}"'})


@router.post("/import/preview", response_model=KbImportPreviewOut)
def import_preview(payload: KbImportIn, actor: User = Depends(require("manage_knowledge")), db: Session = Depends(get_db)):
    return _run_import(db, payload, actor, apply=False)


@router.post("/import", response_model=KbImportOut)
def import_apply(payload: KbImportIn, actor: User = Depends(require("manage_knowledge")), db: Session = Depends(get_db)):
    return _run_import(db, payload, actor, apply=True)


@router.get("/{entry_id}", response_model=KbEntryOut)
def get_entry(entry_id: uuid.UUID, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    entry = _get_or_404(db, entry_id)
    return _out(entry, _emails(db, {entry.updated_by}).get(entry.updated_by))


@router.patch("/{entry_id}", response_model=KbEntryOut)
def patch_entry(
    entry_id: uuid.UUID, payload: KbEntryPatchIn,
    actor: User = Depends(require("manage_knowledge")), db: Session = Depends(get_db),
):
    entry = _get_or_404(db, entry_id)
    if payload.status is not None and payload.status not in kb_service.STATUSES:
        raise AppError("VALIDATION_ERROR", f"Статус должен быть одним из: {', '.join(kb_service.STATUSES)}", 422)
    if payload.title is not None and payload.title.strip():
        entry.title = payload.title.strip()
    if payload.status is not None:
        entry.status = payload.status
    if payload.needs_review is not None:
        entry.needs_review = payload.needs_review
    if payload.data is not None:
        data, errors = kb_service.validate_data(entry.kind, payload.data)
        if errors:
            raise AppError("VALIDATION_ERROR", "Ошибка валидации: " + "; ".join(errors), 422, details=errors)
        ref_errors = kb_service.validate_refs(db, kb_service.collect_refs(data), {(entry.kind, entry.key)})
        if ref_errors:
            raise AppError("KB_REF_NOT_FOUND", "; ".join(ref_errors), 422, details=ref_errors)
        entry.data = data
        if payload.needs_review is None:
            entry.needs_review = False
    entry.updated_by = actor.id
    entry.version += 1
    db.flush()
    kb_service.record_revision(db, entry, "updated", actor.id)
    log_event(db, "kb.updated", actor_user_id=actor.id, payload={"kind": entry.kind, "key": entry.key})
    db.commit()
    db.refresh(entry)
    return _out(entry, actor.email)


@router.delete("/{entry_id}")
def delete_entry(entry_id: uuid.UUID, actor: User = Depends(require("manage_knowledge")), db: Session = Depends(get_db)):
    entry = _get_or_404(db, entry_id)
    refs = kb_service.referencing_entries(db, entry.kind, entry.key, exclude_id=entry.id)
    if refs:
        raise AppError("KB_ENTRY_REFERENCED",
                       "Запись используется в других определениях: " +
                       ", ".join(f"{e.kind}:{e.key}" for e in refs) + ". Сначала снимите ссылки.", 409)
    entry.status = "archived"
    entry.updated_by = actor.id
    entry.version += 1
    db.flush()
    kb_service.record_revision(db, entry, "archived", actor.id)
    log_event(db, "kb.archived", actor_user_id=actor.id, payload={"kind": entry.kind, "key": entry.key})
    db.commit()
    return {"status": "archived", "id": str(entry.id)}


@router.get("/{entry_id}/revisions", response_model=list[KbRevisionOut])
def list_revisions(entry_id: uuid.UUID, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    entry = _get_or_404(db, entry_id)
    rows = db.scalars(select(KbRevision).where(KbRevision.entry_id == entry.id).order_by(KbRevision.id.desc())).all()
    emails = _emails(db, {r.changed_by for r in rows})
    return [KbRevisionOut(version=r.version, action=r.action, changed_at=r.changed_at,
                          changed_by_email=emails.get(r.changed_by), note=r.note,
                          snapshot=r.snapshot or {}) for r in rows]
