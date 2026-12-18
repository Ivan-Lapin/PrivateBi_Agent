import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require, to_user_out
from app.core.errors import AppError
from app.core.rbac import ROLES
from app.core.security import hash_password, validate_password_strength
from app.db.session import get_db
from app.models import User
from app.schemas.users import UserCreateIn, UserOut, UserUpdateIn
from app.services.audit import log_event

router = APIRouter(prefix="/api/users", tags=["users"])


def _validate_roles(roles: list[str]) -> None:
    if not roles:
        raise AppError("VALIDATION_ERROR", "Пользователю должна быть назначена хотя бы одна роль", 422)
    unknown = set(roles) - set(ROLES)
    if unknown:
        raise AppError("VALIDATION_ERROR", f"Неизвестные роли: {', '.join(sorted(unknown))}", 422)


def _active_admins_count(db: Session) -> int:
    return db.scalar(
        select(func.count()).select_from(User).where(
            User.is_active.is_(True), User.roles.any("admin")
        )
    ) or 0


@router.get("", response_model=list[UserOut])
def list_users(_: User = Depends(require("manage_users")), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.email)).all()
    return [to_user_out(u, db) for u in users]


@router.post("", response_model=UserOut, status_code=201)
def create_user(
    payload: UserCreateIn,
    actor: User = Depends(require("manage_users")),
    db: Session = Depends(get_db),
):
    _validate_roles(payload.roles)
    if db.scalar(select(User).where(func.lower(User.email) == payload.email)):
        raise AppError("USER_EMAIL_TAKEN", "Пользователь с таким email уже существует", 409)
    try:
        validate_password_strength(payload.password)
    except ValueError as exc:
        raise AppError("WEAK_PASSWORD", str(exc), 422)

    user = User(
        email=payload.email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        roles=payload.roles,
        must_change_password=True,
    )
    db.add(user)
    db.flush()
    log_event(db, "user.created", actor_user_id=actor.id,
              payload={"user_id": str(user.id), "roles": user.roles})
    db.commit()
    return to_user_out(user, db)


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: uuid.UUID,
    payload: UserUpdateIn,
    actor: User = Depends(require("manage_users")),
    db: Session = Depends(get_db),
):
    user = db.get(User, user_id)
    if user is None:
        raise AppError("NOT_FOUND", "Пользователь не найден", 404)

    if payload.roles is not None:
        _validate_roles(payload.roles)
        user.roles = payload.roles
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if payload.is_active is not None:
        user.is_active = payload.is_active
    if payload.new_password:
        try:
            validate_password_strength(payload.new_password)
        except ValueError as exc:
            raise AppError("WEAK_PASSWORD", str(exc), 422)
        user.password_hash = hash_password(payload.new_password)
        user.must_change_password = True

    db.flush()
    if _active_admins_count(db) == 0:
        db.rollback()
        raise AppError(
            "LAST_ADMIN",
            "Нельзя отключить или лишить роли последнего активного администратора",
            400,
        )

    log_event(
        db, "user.updated", actor_user_id=actor.id,
        payload={"user_id": str(user.id), "fields": sorted(payload.model_dump(exclude_unset=True).keys())},
    )
    db.commit()
    return to_user_out(user, db)
