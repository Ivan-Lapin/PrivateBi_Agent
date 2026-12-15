from sqlalchemy.orm import Session

from app.models import AppSetting

DEFAULTS: dict[str, object] = {
    "business_can_edit_sql": True,
    "allow_auto_execute": True,
}


def get_setting(db: Session, key: str, default=None):
    row = db.get(AppSetting, key)
    if row is not None and isinstance(row.value, dict) and "v" in row.value:
        return row.value["v"]
    if key in DEFAULTS:
        return DEFAULTS[key]
    return default


def set_setting(db: Session, key: str, value, actor_user_id=None) -> AppSetting:
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key, value={"v": value}, updated_by=actor_user_id)
        db.add(row)
    else:
        row.value = {"v": value}
        row.updated_by = actor_user_id
    db.flush()
    return row
