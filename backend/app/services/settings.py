from sqlalchemy.orm import Session

from app.models import AppSetting

DEFAULTS: dict[str, object] = {
    "business_can_edit_sql": True,
    "allow_auto_execute": True,
    # Лимиты импорта (ТЗ п. 8.2)
    "import_max_file_mb": 50,
    "import_max_rows": 200000,
    "import_max_columns": 100,
    "import_max_sheets": 10,
    "import_max_total_mb": 1024,
    # Лимиты выполнения SQL (ТЗ п. 11.3)
    "sql_timeout_seconds": 60,
    "sql_max_rows": 10000,
    "sql_max_result_mb": 20,
    "sql_max_concurrency": 5,
    # Дополнительные запрещённые функции (расширение deny-by-default)
    "sql_forbidden_functions": [],
    # Чаты (ТЗ п. 13)
    "chat_history_turns": 4,
    "chat_store_rows": True,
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
