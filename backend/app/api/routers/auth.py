import datetime as dt

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import COOKIE_NAME, get_current_user, to_user_out
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import (
    create_access_token,
    hash_password,
    validate_password_strength,
    verify_password,
)
from app.db.session import get_db
from app.models import User
from app.schemas.users import ChangePasswordIn, LoginIn, UserOut
from app.services.audit import log_event

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=UserOut)
def login(payload: LoginIn, response: Response, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))

    if user is None or not verify_password(payload.password, user.password_hash):
        log_event(
            db, "auth.login", outcome="failure", error_code="AUTH_INVALID_CREDENTIALS",
            payload={"email": email},
        )
        db.commit()
        raise AppError("AUTH_INVALID_CREDENTIALS", "Неверный email или пароль", 401)

    if not user.is_active:
        log_event(
            db, "auth.login", actor_user_id=user.id, outcome="failure", error_code="AUTH_USER_DISABLED"
        )
        db.commit()
        raise AppError("AUTH_USER_DISABLED", "Учётная запись отключена", 403)

    user.last_login_at = dt.datetime.now(dt.timezone.utc)
    log_event(db, "auth.login", actor_user_id=user.id)
    db.commit()

    settings = get_settings()
    response.set_cookie(
        key=COOKIE_NAME,
        value=create_access_token(str(user.id)),
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_ttl_minutes * 60,
        path="/",
    )
    return to_user_out(user, db)


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"status": "ok"}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return to_user_out(user, db)


@router.post("/change-password")
def change_password(
    payload: ChangePasswordIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, user.password_hash):
        raise AppError("AUTH_INVALID_PASSWORD", "Текущий пароль указан неверно", 400)
    try:
        validate_password_strength(payload.new_password)
    except ValueError as exc:
        raise AppError("WEAK_PASSWORD", str(exc), 422)

    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    log_event(db, "auth.change_password", actor_user_id=user.id)
    db.commit()
    return {"status": "ok"}
