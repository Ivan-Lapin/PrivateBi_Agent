"""Исполнение проверенного SQL: read-only, таймаут, лимиты, очередь (ТЗ п. 11.3)."""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import psycopg

from app.core.errors import AppError
from app.core.security import decrypt_secret
from app.models import DataSource, Dataset
from app.services.tabular import normalize_columns


@dataclass
class SqlLimits:
    timeout_s: int = 60
    max_rows: int = 10000
    max_result_mb: int = 20
    max_concurrency: int = 5

    @property
    def max_bytes(self) -> int:
        return self.max_result_mb * 1024 * 1024


@dataclass
class SqlRunResult:
    columns: list[str]
    rows: list[list]
    row_count: int
    truncated: bool
    duration_ms: int
    sql: str
    warnings: list[str] = field(default_factory=list)


class _Gate:
    """Счётчик одновременных выполнений SQL на инсталляцию."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    def acquire(self, limit: int) -> bool:
        with self._lock:
            if self._active >= max(int(limit), 0):
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._active = max(self._active - 1, 0)


GATE = _Gate()


def dataset_table_name(dataset: Dataset) -> str:
    """Имя таблицы набора в DuckDB (латиница, snake_case)."""
    return normalize_columns([dataset.name])[0]


def _json_safe(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def _pg_error(exc: Exception, timeout_s: int) -> AppError:
    state = getattr(exc, "sqlstate", None)
    raw = str(exc)
    low = raw.lower()
    details = {"sqlstate": state, "db_message": raw[:500]}
    if state == "57014":
        return AppError("SQL_TIMEOUT", f"Запрос превысил лимит времени {timeout_s} с и был остановлен", 504, details)
    if state == "42501":
        return AppError("SQL_PERMISSION_DENIED",
                        "У учётной записи PostgreSQL нет прав на чтение указанного объекта", 403, details)
    if state == "42P01":
        return AppError("SQL_TABLE_NOT_FOUND",
                        "Объект не найден в базе — возможно, схема изменилась; обновите схему источника", 400, details)
    if state == "42703":
        return AppError("SQL_COLUMN_NOT_FOUND", "Столбец не найден — проверьте имена полей", 400, details)
    if state == "42883":
        return AppError("SQL_FUNCTION_NOT_FOUND", "Функция не найдена в базе данных", 400, details)
    if state == "42601":
        return AppError("SQL_PARSE_ERROR", "Синтаксическая ошибка SQL на стороне PostgreSQL", 400, details)
    if state is None and ("connection refused" in low or "could not connect" in low
                          or "connection failed" in low or "timeout expired" in low
                          or "server closed the connection" in low
                          or "name or service not known" in low
                          or "could not translate host name" in low):
        return AppError("SOURCE_UNAVAILABLE",
                        "PostgreSQL недоступен — сервер не отвечает или отклоняет подключение", 502, details)
    if state and str(state).startswith("08"):
        return AppError("SOURCE_UNAVAILABLE", "PostgreSQL недоступен", 502, details)
    return AppError("SQL_EXECUTION_ERROR", "Ошибка выполнения SQL-запроса", 400, details)

def _collect(cur, limits: SqlLimits) -> tuple[list[str], list[list], bool]:
    columns = [d.name if hasattr(d, "name") else d[0] for d in (cur.description or [])]
    rows: list[list] = []
    size = 0
    truncated = False
    while True:
        batch = cur.fetchmany(500)
        if not batch:
            break
        for raw in batch:
            if len(rows) >= limits.max_rows or size >= limits.max_bytes:
                truncated = True
                break
            row = [_json_safe(v) for v in raw]
            size += len(json.dumps(row, ensure_ascii=False, default=str).encode("utf-8"))
            rows.append(row)
        if truncated:
            break
    return columns, rows, truncated


def _warnings(truncated: bool, limits: SqlLimits, row_count: int) -> list[str]:
    if not truncated:
        return []
    return [
        f"Выборка усечена: показаны первые {row_count} строк "
        f"(лимит {limits.max_rows} строк / {limits.max_result_mb} МБ). "
        "Результат неполный — добавьте фильтры или агрегацию."
    ]


def run_pg(ds: DataSource, sql: str, limits: SqlLimits) -> SqlRunResult:
    started = time.perf_counter()
    try:
        password = decrypt_secret(ds.password_enc)
    except ValueError as exc:
        raise AppError("SECRET_DECRYPT_FAILED", "Не удалось расшифровать пароль источника", 500) from exc

    kwargs = dict(
        host=ds.host, port=ds.port, dbname=ds.dbname, user=ds.username, password=password,
        connect_timeout=min(int(ds.connect_timeout or 10), 10),
        application_name="privatebi_agent",
        options=f"-c default_transaction_read_only=on -c statement_timeout={int(limits.timeout_s) * 1000}",
        sslmode=ds.ssl_mode,
    )
    if ds.ssl_root_cert:
        kwargs["sslrootcert"] = ds.ssl_root_cert

    try:
        with psycopg.connect(**kwargs) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(sql)
                columns, rows, truncated = _collect(cur, limits)
    except psycopg.Error as exc:
        raise _pg_error(exc, limits.timeout_s) from exc

    return SqlRunResult(
        columns=columns, rows=rows, row_count=len(rows), truncated=truncated,
        duration_ms=int((time.perf_counter() - started) * 1000), sql=sql,
        warnings=_warnings(truncated, limits, len(rows)),
    )


def run_duckdb(dataset: Dataset, sql: str, limits: SqlLimits) -> SqlRunResult:
    try:
        import duckdb
    except ImportError as exc:
        raise AppError("ENGINE_UNAVAILABLE", "Движок DuckDB недоступен", 500) from exc

    parquet = Path(dataset.parquet_path)
    if not parquet.exists():
        raise AppError("DATASET_FILE_MISSING", "Файл данных набора не найден", 410)

    started = time.perf_counter()
    slug = dataset_table_name(dataset)
    con = duckdb.connect(":memory:")
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        escaped = str(parquet).replace("'", "''")
        con.execute(f'CREATE VIEW "{slug}" AS SELECT * FROM read_parquet(\'{escaped}\')')
        future = pool.submit(con.execute, sql)
        try:
            res = future.result(timeout=limits.timeout_s)
        except FuturesTimeoutError as exc:
            con.interrupt()
            raise AppError("SQL_TIMEOUT",
                           f"Запрос превысил лимит времени {limits.timeout_s} с и был остановлен", 504) from exc
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            low = str(exc).lower()
            if "interrupt" in low or "timeout" in low:
                raise AppError("SQL_TIMEOUT", "Запрос был прерван по таймауту", 504,
                                {"db_message": str(exc)[:500]}) from exc
            details = {"db_message": str(exc)[:500]}
            if "referenced column" in low or ("column" in low and "not found" in low):
                raise AppError("SQL_COLUMN_NOT_FOUND", "Столбец не найден — проверьте имена полей", 400, details) from exc
            if "table" in low and ("not found" in low or "does not exist" in low):
                raise AppError("SQL_TABLE_NOT_FOUND", "Таблица не найдена — проверьте имя набора", 400, details) from exc
            if "parser error" in low or "syntax error" in low:
                raise AppError("SQL_PARSE_ERROR", "Синтаксическая ошибка SQL", 400, details) from exc
            raise AppError("SQL_EXECUTION_ERROR", "Ошибка выполнения SQL-запроса", 400, details) from exc

        columns = [d[0] for d in (res.description or [])]
        rows: list[list] = []
        size = 0
        truncated = False
        while True:
            batch = res.fetchmany(500)
            if not batch:
                break
            for raw in batch:
                if len(rows) >= limits.max_rows or size >= limits.max_bytes:
                    truncated = True
                    break
                row = [_json_safe(v) for v in raw]
                size += len(json.dumps(row, ensure_ascii=False, default=str).encode("utf-8"))
                rows.append(row)
            if truncated:
                break
    finally:
        pool.shutdown(wait=False)
        con.close()

    return SqlRunResult(
        columns=columns, rows=rows, row_count=len(rows), truncated=truncated,
        duration_ms=int((time.perf_counter() - started) * 1000), sql=sql,
        warnings=_warnings(truncated, limits, len(rows)),
    )


def execute_sql(kind: str, obj, sql: str, limits: SqlLimits) -> SqlRunResult:
    if not GATE.acquire(limits.max_concurrency):
        raise AppError(
            "TOO_MANY_QUERIES",
            f"Сейчас выполняется максимум одновременных запросов ({limits.max_concurrency}). Повторите позже.",
            429,
        )
    try:
        if kind == "pg":
            return run_pg(obj, sql, limits)
        return run_duckdb(obj, sql, limits)
    finally:
        GATE.release()
