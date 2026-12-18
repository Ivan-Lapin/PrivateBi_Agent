from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import get_db
from app.models import AuditEvent, DataSource, Dataset, KbEntry, User
from app.services import llm as llm_service
from app.services.audit import log_event
from app.services.settings import get_setting, set_setting

router = APIRouter(prefix="/api/system", tags=["system"])

INT_LIMITS: dict[str, tuple[int, int]] = {
    "import_max_file_mb": (1, 500),
    "import_max_rows": (1, 2000000),
    "import_max_columns": (1, 500),
    "import_max_sheets": (1, 50),
    "import_max_total_mb": (1, 100000),
    "sql_timeout_seconds": (1, 600),
    "sql_max_rows": (1, 200000),
    "sql_max_result_mb": (1, 200),
    "sql_max_concurrency": (1, 50),
    "chat_history_turns": (0, 20),
}
BOOL_KEYS = ("business_can_edit_sql", "allow_auto_execute", "chat_store_rows")


def _settings_out(db: Session) -> dict:
    out: dict[str, Any] = {}
    for key, (lo, _hi) in INT_LIMITS.items():
        out[key] = int(get_setting(db, key, lo))
    for key in BOOL_KEYS:
        out[key] = bool(get_setting(db, key, True))
    out["sql_forbidden_functions"] = list(get_setting(db, "sql_forbidden_functions", []) or [])
    return out


@router.get("/settings")
def get_system_settings(_: User = Depends(require("manage_settings")), db: Session = Depends(get_db)):
    return _settings_out(db)


@router.put("/settings")
def put_system_settings(payload: dict[str, Any],
                        actor: User = Depends(require("manage_settings")),
                        db: Session = Depends(get_db)):
    known = set(INT_LIMITS) | set(BOOL_KEYS) | {"sql_forbidden_functions"}
    unknown = sorted(k for k in payload if k not in known)
    if unknown:
        raise AppError("VALIDATION_ERROR", f"Неизвестные параметры: {', '.join(unknown)}", 422)
    for key, value in payload.items():
        if key in INT_LIMITS:
            lo, hi = INT_LIMITS[key]
            if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
                raise AppError("VALIDATION_ERROR", f"{key}: целое число от {lo} до {hi}", 422)
            set_setting(db, key, int(value), actor.id)
        elif key in BOOL_KEYS:
            if not isinstance(value, bool):
                raise AppError("VALIDATION_ERROR", f"{key}: ожидается true или false", 422)
            set_setting(db, key, value, actor.id)
        else:
            if not isinstance(value, list):
                raise AppError("VALIDATION_ERROR", "sql_forbidden_functions: ожидается список строк", 422)
            set_setting(db, key, [str(x).strip().lower() for x in value if str(x).strip()], actor.id)
    log_event(db, "settings.updated", actor_user_id=actor.id, payload={"keys": sorted(payload)})
    db.commit()
    return _settings_out(db)


@router.get("/status")
def system_status(_: User = Depends(require("view_audit")), db: Session = Depends(get_db)):
    cfg = llm_service.get_config(db)
    last = cfg.get("last_test") or {}
    db_ok = True
    try:
        db.execute(select(func.count()).select_from(User))
    except Exception:  # noqa: BLE001
        db_ok = False
    return {
        "version": "0.2.0",
        "env": get_settings().env,
        "db": "ok" if db_ok else "error",
        "llm": {
            "provider": cfg.get("provider"),
            "model": cfg.get("model"),
            "configured": bool(cfg.get("base_url") and cfg.get("model")),
            "last_test_ok": last.get("ok"),
            "last_test_code": last.get("code"),
            "last_test_at": last.get("at"),
        },
        "counts": {
            "users": int(db.scalar(select(func.count()).select_from(User)) or 0),
            "sources": int(db.scalar(select(func.count()).select_from(DataSource)) or 0),
            "datasets": int(db.scalar(select(func.count()).select_from(Dataset)) or 0),
            "kb_active": int(db.scalar(select(func.count()).select_from(KbEntry)
                                       .where(KbEntry.status == "active")) or 0),
            "audit_events": int(db.scalar(select(func.count()).select_from(AuditEvent)) or 0),
        },
    }
