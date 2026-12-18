"""Подключение к PostgreSQL заказчика: проверка и чтение метаданных.

Все сессии открываются с default_transaction_read_only=on и statement_timeout —
приложение физически не может писать в базу заказчика.
"""
import time
from dataclasses import dataclass

import psycopg


@dataclass
class CheckResult:
    ok: bool
    code: str
    message: str
    duration_ms: int
    diagnostics: str = ""


def _conn_kwargs(host, port, dbname, username, password, ssl_mode="prefer",
                 ssl_root_cert=None, connect_timeout=10, statement_timeout_ms=5000) -> dict:
    kwargs = dict(
        host=host, port=port, dbname=dbname, user=username, password=password,
        connect_timeout=connect_timeout, application_name="privatebi_agent",
        options=f"-c default_transaction_read_only=on -c statement_timeout={statement_timeout_ms}",
        sslmode=ssl_mode,
    )
    if ssl_root_cert:
        kwargs["sslrootcert"] = ssl_root_cert
    return kwargs


def classify_error(exc: Exception) -> tuple[str, str, str]:
    """Возвращает (код, понятное пользователю сообщение, техническая диагностика)."""
    sqlstate = getattr(exc, "sqlstate", None)
    text = str(exc)
    low = text.lower()

    if sqlstate in ("28P01", "28000") or "password authentication failed" in low \
            or "no password supplied" in low or ("role" in low and "does not exist" in low):
        return "AUTH_FAILED", "Не удалось войти в PostgreSQL: неверный пользователь или пароль", text
    if sqlstate == "3D000" or ("does not exist" in low and "database" in low):
        return "DATABASE_NOT_FOUND", "Указанная база данных не найдена на сервере PostgreSQL", text
    if sqlstate == "42501" or "permission denied" in low:
        return "DB_PERMISSION_DENIED", "У учётной записи PostgreSQL недостаточно прав на чтение", text
    if sqlstate == "57014" or "timeout" in low:
        return "TIMEOUT", "Истекло время ожидания подключения к PostgreSQL", text
    if "could not translate host name" in low or "name or service not known" in low:
        return "HOST_UNKNOWN", "Не удалось разрешить имя хоста PostgreSQL", text
    if "connection refused" in low:
        return "CONNECTION_REFUSED", "PostgreSQL отклонил подключение: проверьте хост и порт", text
    if "ssl" in low:
        return "SSL_ERROR", "Ошибка TLS/SSL при подключении к PostgreSQL", text
    if sqlstate and str(sqlstate).startswith("08"):
        return "CONNECTION_FAILED", "PostgreSQL недоступен: сервер не отвечает", text
    return "CONNECTION_FAILED", "Не удалось подключиться к PostgreSQL", text


def check_connection(host, port, dbname, username, password, ssl_mode="prefer",
                     ssl_root_cert=None, connect_timeout=10) -> CheckResult:
    started = time.perf_counter()
    try:
        with psycopg.connect(**_conn_kwargs(
            host, port, dbname, username, password, ssl_mode, ssl_root_cert, connect_timeout,
            statement_timeout_ms=5000,
        )) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database(), current_user")
                db, dbuser = cur.fetchone()
                cur.execute("SELECT count(*) FROM pg_class")
                (objects_visible,) = cur.fetchone()
        ms = int((time.perf_counter() - started) * 1000)
        return CheckResult(
            True, "SOURCE_OK",
            f"Подключение успешно: база «{db}», пользователь «{dbuser}», видимых объектов: {objects_visible}",
            ms,
        )
    except Exception as exc:  # noqa: BLE001
        ms = int((time.perf_counter() - started) * 1000)
        code, message, diag = classify_error(exc)
        return CheckResult(False, code, message, ms, diagnostics=diag)


# Общий отбор: объекты, видимые учётной записи (USAGE на схему + SELECT на объект).
OBJECTS_CTE = """
WITH objs AS (
    SELECT c.oid,
           n.nspname AS schema_name,
           c.relname AS object_name,
           CASE WHEN c.relkind IN ('r', 'p') THEN 'table'
                WHEN c.relkind = 'v' THEN 'view'
                ELSE 'matview' END AS object_type
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'v', 'm')
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND n.nspname NOT LIKE 'pg\\_toast%'
      AND n.nspname NOT LIKE 'pg\\_temp%'
      AND has_schema_privilege(n.oid, 'USAGE')
      AND has_table_privilege(c.oid, 'SELECT')
)
"""

OBJECTS_SQL = OBJECTS_CTE + """
SELECT schema_name, object_name, object_type, oid
FROM objs
ORDER BY schema_name, object_name
"""

COLUMNS_SQL = OBJECTS_CTE + """
SELECT o.schema_name, o.object_name, a.attname, a.attnum,
       format_type(a.atttypid, a.atttypmod), NOT a.attnotnull
FROM objs o
JOIN pg_attribute a ON a.attrelid = o.oid
WHERE a.attnum > 0 AND NOT a.attisdropped
ORDER BY o.schema_name, o.object_name, a.attnum
"""

PK_SQL = OBJECTS_CTE + """
SELECT o.schema_name, o.object_name, a.attname
FROM objs o
JOIN pg_constraint con ON con.conrelid = o.oid AND con.contype = 'p'
CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute a ON a.attrelid = o.oid AND a.attnum = k.attnum
ORDER BY o.schema_name, o.object_name, k.ord
"""

FK_SQL = OBJECTS_CTE + """
SELECT o.schema_name, o.object_name, con.conname,
       (SELECT array_agg(att.attname::text ORDER BY u.ord)
          FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
          JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = u.attnum) AS cols,
       rn.nspname AS ref_schema, rc.relname AS ref_table,
       (SELECT array_agg(att.attname::text ORDER BY u.ord)
          FROM unnest(con.confkey) WITH ORDINALITY AS u(attnum, ord)
          JOIN pg_attribute att ON att.attrelid = con.confrelid AND att.attnum = u.attnum) AS ref_cols
FROM objs o
JOIN pg_constraint con ON con.conrelid = o.oid AND con.contype = 'f'
JOIN pg_class rc ON rc.oid = con.confrelid
JOIN pg_namespace rn ON rn.oid = rc.relnamespace
ORDER BY o.schema_name, o.object_name, con.conname
"""


def introspect_objects(host, port, dbname, username, password, ssl_mode="prefer",
                       ssl_root_cert=None, connect_timeout=10) -> list[dict]:
    with psycopg.connect(**_conn_kwargs(
        host, port, dbname, username, password, ssl_mode, ssl_root_cert, connect_timeout,
        statement_timeout_ms=30000,
    )) as conn:
        with conn.cursor() as cur:
            cur.execute(OBJECTS_SQL)
            rows = cur.fetchall()
            if not rows:
                return []

            objects: dict[tuple[str, str], dict] = {}
            for schema_name, object_name, object_type, _oid in rows:
                objects[(schema_name, object_name)] = {
                    "schema_name": schema_name,
                    "object_name": object_name,
                    "object_type": object_type,
                    "columns": [],
                    "primary_key": [],
                    "foreign_keys": [],
                }

            cur.execute(COLUMNS_SQL)
            for schema_name, object_name, name, ordinal, dtype, nullable in cur.fetchall():
                obj = objects.get((schema_name, object_name))
                if obj is not None:
                    obj["columns"].append({
                        "name": name, "ordinal": ordinal,
                        "data_type": dtype, "is_nullable": bool(nullable),
                    })

            cur.execute(PK_SQL)
            for schema_name, object_name, name in cur.fetchall():
                obj = objects.get((schema_name, object_name))
                if obj is not None:
                    obj["primary_key"].append(name)

            cur.execute(FK_SQL)
            for schema_name, object_name, name, cols, ref_schema, ref_table, ref_cols in cur.fetchall():
                obj = objects.get((schema_name, object_name))
                if obj is not None:
                    obj["foreign_keys"].append({
                        "name": name, "columns": list(cols or []), "ref_schema": ref_schema,
                        "ref_table": ref_table, "ref_columns": list(ref_cols or []),
                    })

    return list(objects.values())
