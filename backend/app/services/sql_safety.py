"""AST-валидация SQL (ТЗ п. 11.1–11.2): deny-by-default.

Разрешены только SELECT и WITH-выражения, завершающиеся чтением.
Все таблицы и функции проверяются по allowlist; запрос оборачивается
внешним LIMIT, чтобы контролировать объём выборки.
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

MAX_SQL_LENGTH = 20000

_ALLOWED_ROOTS: tuple[type, ...] = tuple(
    t for t in (exp.Select, getattr(exp, "SetOperation", None)) if t is not None
)

_FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter",
    "TruncateTable", "Truncate", "Grant", "Revoke", "Copy", "Set", "SetItem",
    "Use", "Transaction", "Commit", "Rollback", "Pragma", "Attach", "Detach",
    "Command", "LoadData", "Kill", "Analyze", "Describe", "Cache", "Show",
    "Comment", "Explain", "Lock", "Into", "Fetch", "Declare", "Prepare", "Execute",
)
_FORBIDDEN_NODE_TYPES: tuple[type, ...] = tuple(
    getattr(exp, name) for name in _FORBIDDEN_NODE_NAMES if hasattr(exp, name)
)

FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset({
    # PostgreSQL: побочные эффекты, файловая система, управление сессией
    "pg_sleep", "pg_sleep_for", "pg_sleep_until",
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
    "pg_ls_logdir", "pg_ls_waldir", "pg_ls_tmpdir", "pg_ls_archive_statusdir",
    "lo_import", "lo_export", "lo_get", "lo_put", "lo_create", "lo_unlink", "lo_from_bytea",
    "dblink", "dblink_exec", "dblink_connect", "dblink_connect_u", "dblink_send_query",
    "set_config", "current_setting",
    "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf", "pg_rotate_logfile",
    "pg_switch_wal", "pg_create_restore_point", "pg_promote",
    "pg_advisory_lock", "pg_advisory_xact_lock", "pg_advisory_unlock", "pg_try_advisory_lock",
    "pg_notify", "pg_stat_reset", "pg_stat_clear_snapshot",
    "nextval", "setval", "currval", "lastval", "txid_current", "pg_current_xact_id",
    "query_to_xml", "query_to_xmlschema", "table_to_xml", "database_to_xml",
    "pg_export_snapshot", "pg_import_snapshot",
    # DuckDB: файлы, окружение, внешние БД
    "read_csv", "read_csv_auto", "read_parquet", "parquet_scan", "parquet_metadata",
    "read_json", "read_json_auto", "read_ndjson", "read_ndjson_auto",
    "read_text", "read_blob", "read_xlsx", "glob", "sniff_csv",
    "sqlite_scan", "sqlite_attach", "postgres_scan", "postgres_attach",
    "mysql_scan", "mysql_attach", "iceberg_scan", "delta_scan", "http_get",
    "getenv", "setvariable", "current_query", "duckdb_settings",
})


class SqlSafetyError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


@dataclass
class ValidatedSql:
    final_sql: str
    root_type: str
    tables: list[str]
    functions: list[str]
    limit: int


def _func_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name or "").lower()
    try:
        name = node.sql_name()
    except Exception:  # noqa: BLE001
        name = ""
    return (name or type(node).__name__).lower()


def validate_sql(
    sql: str,
    *,
    dialect: str,
    allowed_tables: set[str],
    max_rows: int,
    extra_forbidden: frozenset[str] = frozenset(),
) -> ValidatedSql:
    if not isinstance(sql, str) or not sql.strip():
        raise SqlSafetyError("SQL_EMPTY", "SQL-запрос пуст")
    text = sql.strip()
    if len(text) > MAX_SQL_LENGTH:
        raise SqlSafetyError("SQL_TOO_LONG", f"Длина SQL превышает {MAX_SQL_LENGTH} символов")

    try:
        parsed = sqlglot.parse(text, read=dialect)
    except Exception as exc:  # sqlglot.errors.ParseError и т.п.
        raise SqlSafetyError("SQL_PARSE_ERROR", "Не удалось разобрать SQL: проверьте синтаксис запроса") from exc

    statements = [s for s in parsed if s is not None]
    if not statements:
        raise SqlSafetyError("SQL_EMPTY", "SQL-запрос пуст")
    if len(statements) > 1:
        raise SqlSafetyError(
            "SQL_MULTIPLE_STATEMENTS",
            "Запрос содержит несколько команд: разрешена ровно одна команда чтения",
        )

    stmt = statements[0]
    while isinstance(stmt, exp.Subquery) and stmt.this is not None:
        stmt = stmt.this

    if isinstance(stmt, exp.Command):
        raise SqlSafetyError("SQL_NOT_SELECT", "Команда не является запросом на чтение (SELECT)")
    if not isinstance(stmt, _ALLOWED_ROOTS):
        if isinstance(stmt, _FORBIDDEN_NODE_TYPES):
            raise SqlSafetyError(
                "SQL_FORBIDDEN",
                f"Операция {type(stmt).__name__.upper()} запрещена: разрешены только запросы чтения",
            )
        raise SqlSafetyError("SQL_NOT_SELECT", "Разрешены только запросы чтения (SELECT и WITH … SELECT)")

    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_NODE_TYPES):
            raise SqlSafetyError(
                "SQL_FORBIDDEN",
                f"Конструкция {type(node).__name__.upper()} запрещена: разрешены только запросы чтения",
            )

    forbidden_funcs = FORBIDDEN_FUNCTIONS | set(extra_forbidden)
    functions: list[str] = []
    for node in stmt.find_all(exp.Func):
        name = _func_name(node)
        if not name:
            continue
        functions.append(name)
        if name in forbidden_funcs:
            raise SqlSafetyError("SQL_FORBIDDEN", f"Функция {name} запрещена политикой приложения")

    cte_names = {str(cte.alias_or_name or "").lower() for cte in stmt.find_all(exp.CTE)}
    tables: list[str] = []
    for table in stmt.find_all(exp.Table):
        name = str(table.name or "").lower()
        db = str(table.db or "").lower()
        catalog = str(table.catalog or "").lower()
        if not name:
            raise SqlSafetyError("SQL_TABLE_NOT_ALLOWED",
                                 "В запросе есть источник данных, который не удалось проверить")
        if not db and not catalog and name in cte_names:
            continue
        if catalog:
            raise SqlSafetyError("SQL_TABLE_NOT_ALLOWED", "Обращение к другой базе данных запрещено")
        full = f"{db}.{name}" if db else name
        if full not in allowed_tables and name not in allowed_tables:
            hint = "" if db else " (укажите схему: schema.table)"
            raise SqlSafetyError(
                "SQL_TABLE_NOT_ALLOWED",
                f"Объект «{full}» не входит в разрешённый каталог{hint}",
                {"table": full},
            )
        if full not in tables:
            tables.append(full)

    body = text.rstrip().rstrip(";").strip()
    final_sql = f"SELECT * FROM (\n{body}\n) AS _pbi_q LIMIT {int(max_rows) + 1}"
    root_type = "select" if isinstance(stmt, exp.Select) else "set_operation"
    return ValidatedSql(final_sql=final_sql, root_type=root_type, tables=tables,
                        functions=sorted(set(functions)), limit=int(max_rows))
