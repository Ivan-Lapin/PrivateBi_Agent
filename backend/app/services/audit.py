from sqlalchemy.orm import Session

from app.models import AuditEvent

SENSITIVE_MARKERS = ("password", "secret", "token", "key", "hash")


def _mask(value):
    if isinstance(value, dict):
        return {
            k: ("***" if any(m in str(k).lower() for m in SENSITIVE_MARKERS) else _mask(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask(v) for v in value]
    return value


def log_event(
    db: Session,
    event_type: str,
    *,
    actor_user_id=None,
    outcome: str = "success",
    error_code: str | None = None,
    chat_id=None,
    source_id=None,
    payload: dict | None = None,
    duration_ms: int | None = None,
) -> AuditEvent:
    event = AuditEvent(
        event_type=event_type,
        actor_user_id=actor_user_id,
        outcome=outcome,
        error_code=error_code,
        chat_id=chat_id,
        source_id=source_id,
        duration_ms=duration_ms,
        payload=_mask(payload or {}),
    )
    db.add(event)
    return event
