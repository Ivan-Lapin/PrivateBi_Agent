import uuid

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.rbac import permissions_for
from app.core.security import decode_token
from app.db.session import get_db
from app.models import User
from app.schemas.users import UserOut
from app.services.settings import get_setting

COOKIE_NAME = "pbi_token"


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise AppError("UNAUTHENTICATED", "Требуется вход в систему", 401)
    raw_id = decode_token(token)
    if not raw_id:
        raise AppError("UNAUTHENTICATED", "Сессия недействительна или истекла", 401)
    try:
        user_id = uuid.UUID(raw_id)
    except ValueError:
        raise AppError("UNAUTHENTICATED", "Сессия недействительна или истекла", 401)
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise AppError("UNAUTHENTICATED", "Учётная запись не найдена или отключена", 401)
    return user


def permissions_of(user: User, db: Session) -> set[str]:
    business_can_edit_sql = bool(get_setting(db, "business_can_edit_sql", True))
    return permissions_for(user.roles, business_can_edit_sql=business_can_edit_sql)


def require(permission: str):
    def dependency(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
        if permission not in permissions_of(user, db):
            raise AppError("FORBIDDEN", "Недостаточно прав для выполнения действия", 403)
        return user

    return dependency


def to_user_out(user: User, db: Session) -> UserOut:
    out = UserOut.model_validate(user)
    out.permissions = sorted(permissions_of(user, db))
    return out
