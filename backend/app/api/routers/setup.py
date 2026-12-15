from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import to_user_out
from app.core.errors import AppError
from app.core.security import hash_password, validate_password_strength
from app.db.session import get_db
from app.models import User
from app.schemas.users import SetupInitIn, UserOut
from app.services.audit import log_event

router = APIRouter(prefix="/api/setup", tags=["setup"])


@router.get("/status")
def setup_status(db: Session = Depends(get_db)):
    total = db.scalar(select(func.count()).select_from(User)) or 0
    return {"needs_setup": total == 0}


@router.post("/init", response_model=UserOut, status_code=201)
def setup_init(payload: SetupInitIn, db: Session = Depends(get_db)):
    total = db.scalar(select(func.count()).select_from(User)) or 0
    if total > 0:
        raise AppError("SETUP_ALREADY_DONE", "Первичная настройка уже выполнена", 409)
    try:
        validate_password_strength(payload.password)
    except ValueError as exc:
        raise AppError("WEAK_PASSWORD", str(exc), 422)

    user = User(
        email=payload.email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        roles=["admin"],
    )
    db.add(user)
    db.flush()
    log_event(db, "setup.init", actor_user_id=user.id, payload={"email": user.email})
    db.commit()
    return to_user_out(user, db)
