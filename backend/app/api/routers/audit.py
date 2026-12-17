from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require
from app.db.session import get_db
from app.models import AuditEvent, User

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit_events(
    event_type: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require("view_audit")),
    db: Session = Depends(get_db),
):
    stmt = select(AuditEvent).order_by(AuditEvent.id.desc())
    if event_type:
        stmt = stmt.where(AuditEvent.event_type.like(f"{event_type}%"))
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    rows = db.scalars(stmt.offset(offset).limit(limit)).all()
    actor_ids = {r.actor_user_id for r in rows if r.actor_user_id}
    emails: dict = {}
    if actor_ids:
        for u in db.scalars(select(User).where(User.id.in_(actor_ids))).all():
            emails[u.id] = u.email
    return [
        {
            "id": r.id, "ts": r.ts, "actor_email": emails.get(r.actor_user_id),
            "event_type": r.event_type, "outcome": r.outcome, "error_code": r.error_code,
            "chat_id": r.chat_id, "source_id": r.source_id, "duration_ms": r.duration_ms,
            "payload": r.payload or {},
        }
        for r in rows
    ]
