"""Оркестрация вопроса: контекст -> LLM -> валидация SQL -> выполнение -> ответ (ТЗ п. 10.3)."""
from __future__ import annotations

import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models import KbEntry, User
from app.schemas.ask import AskIn, AskOut, RuleOut
from app.services import llm as llm_service
from app.services import sql_executor, sql_safety
from app.services.audit import log_event
from app.services.llm_context import build_context, resolve_target
from app.services.settings import get_setting

MAX_ATTEMPTS = 2
# Ошибки исполнения, после которых модель получает шанс исправить SQL (неверные имена объектов)
RETRYABLE_EXEC_CODES = {"SQL_COLUMN_NOT_FOUND", "SQL_TABLE_NOT_FOUND",
                        "SQL_FUNCTION_NOT_FOUND", "SQL_PARSE_ERROR"}


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _limits(db: Session) -> sql_executor.SqlLimits:
    return sql_executor.SqlLimits(
        timeout_s=int(get_setting(db, "sql_timeout_seconds", 60)),
        max_rows=int(get_setting(db, "sql_max_rows", 10000)),
        max_result_mb=int(get_setting(db, "sql_max_result_mb", 20)),
        max_concurrency=int(get_setting(db, "sql_max_concurrency", 5)),
    )


def _llm_ready(cfg: dict) -> bool:
    last = cfg.get("last_test") or {}
    return bool(cfg.get("base_url") and cfg.get("model")
                and cfg.get("is_active", True) and last.get("ok"))


def _str_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if str(x).strip()][:10]


def _fmt_value(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "да" if v else "нет"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return str(v)


def summarize_result(columns: list[str], rows: list[list], truncated: bool) -> str:
    if not rows:
        return "Запрос выполнен, но по указанным условиям данных не найдено (пустая выборка)."
    if len(rows) == 1 and len(columns) == 1:
        return f"Результат: {columns[0]} = {_fmt_value(rows[0][0])}."
    parts = [f"Получено строк: {len(rows)}."]
    if truncated:
        parts.append("Выборка усечена по лимиту — результат неполный.")
    for row in rows[:5]:
        items = ", ".join(f"{col}: {_fmt_value(val)}" for col, val in zip(columns, row))
        parts.append(f"• {items}")
    if len(rows) > 5:
        parts.append(f"… и ещё {len(rows) - 5} строк.")
    return "\n".join(parts)


def _resolve_rules(db: Session, raw_rules) -> list[RuleOut]:
    if not isinstance(raw_rules, list):
        return []
    out: list[RuleOut] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_rules:
        kind, _, key = str(item).partition(":")
        if not key or (kind, key) in seen:
            continue
        seen.add((kind, key))
        e = db.scalar(select(KbEntry).where(KbEntry.kind == kind, KbEntry.key == key))
        if e is not None:
            out.append(RuleOut(kind=e.kind, key=e.key, title=e.title, version=e.version))
    return out


def _clean_chart(chart, columns: list[str]) -> dict | None:
    if not isinstance(chart, dict):
        return None
    ctype = str(chart.get("type") or "").lower()
    if ctype not in ("bar", "line", "pie", "table"):
        return None
    x, y = chart.get("x"), chart.get("y")
    if ctype != "table" and (x not in columns or y not in columns):
        return None
    out = {"type": ctype}
    if x in columns:
        out["x"] = x
    if y in columns:
        out["y"] = y
    return out


def _exec_retry_note(exc: AppError) -> str:
    note = f"SQL не выполнился в базе данных: {exc.message}."
    details = exc.details if isinstance(getattr(exc, "details", None), dict) else {}
    db_message = str(details.get("db_message") or "").strip()
    if db_message:
        note += f" Сообщение базы данных: {db_message[:300]}."
    note += " Проверь имена таблиц и столбцов по блоку «Доступные объекты» и верни JSON с исправленным SQL."
    return note


def ask(db: Session, actor: User, payload: AskIn, history: str = "") -> AskOut:
    started = time.perf_counter()
    cfg = llm_service.get_config(db)
    if not _llm_ready(cfg):
        raise AppError(
            "LLM_NOT_CONFIGURED",
            "Модель не настроена или тест соединения не пройден. Обратитесь к администратору.",
            409,
        )

    target = resolve_target(db, payload.target_type, payload.target_id)
    target_info = {"type": payload.target_type, "id": str(target.obj.id), "name": target.name}
    context = build_context(db, target, payload.question, history)
    messages = llm_service.build_messages(context, payload.question)
    lim = _limits(db)
    extra_forbidden = frozenset(
        str(x).strip().lower()
        for x in (get_setting(db, "sql_forbidden_functions", []) or [])
        if str(x).strip()
    )
    model_name = str(cfg.get("model") or "")
    llm_ms = 0
    attempts = 0
    last_code = "LLM_BAD_FORMAT"
    last_message = "Модель вернула ответ в неожиданном формате"
    sql_candidate: str | None = None
    final_response: dict = {}
    validated = None
    res = None

    while attempts < MAX_ATTEMPTS:
        attempts += 1
        try:
            content, ms = llm_service.chat_completion(cfg, messages)
        except llm_service.LlmError as exc:
            log_event(db, "llm.ask", actor_user_id=actor.id, outcome="failure",
                      error_code=exc.code, source_id=target.source_id,
                      duration_ms=_ms(started),
                      payload={"model": model_name, "attempt": attempts, "stage": "llm"})
            db.commit()
            status = 504 if exc.code == "LLM_TIMEOUT" else 502
            raise AppError(exc.code, exc.message, status) from exc
        llm_ms += ms

        try:
            response = llm_service.parse_json_reply(content)
        except ValueError:
            last_code, last_message = "LLM_BAD_FORMAT", "Модель вернула ответ не в формате JSON"
            if attempts < MAX_ATTEMPTS:
                messages = messages + [
                    {"role": "assistant", "content": content[:2000]},
                    {"role": "user", "content":
                        "Ответ не является корректным JSON. Верни только JSON по заданной схеме, без markdown и пояснений."},
                ]
            continue

        decision = str(response.get("decision") or "").strip().lower()
        if decision == "clarify":
            question_out = (str(response.get("clarifying_question") or "").strip()
                            or "Уточните, пожалуйста, формулировку вопроса.")
            out = AskOut(
                status="clarify", question=payload.question, target=target_info,
                clarifying_question=question_out,
                assumptions=_str_list(response.get("assumptions")),
                llm={"model": model_name, "attempts": attempts, "duration_ms": llm_ms},
                durations={"llm_ms": llm_ms, "total_ms": _ms(started)},
            )
            log_event(db, "llm.ask", actor_user_id=actor.id, source_id=target.source_id,
                      duration_ms=_ms(started),
                      payload={"model": model_name, "attempts": attempts, "decision": "clarify"})
            db.commit()
            return out

        if decision == "refuse":
            out = AskOut(
                status="refused", question=payload.question, target=target_info,
                refusal_reason=(str(response.get("refusal_reason") or "").strip()
                                or "Запрос не может быть выполнен в рамках разрешённых данных и правил."),
                assumptions=_str_list(response.get("assumptions")),
                llm={"model": model_name, "attempts": attempts, "duration_ms": llm_ms},
                durations={"llm_ms": llm_ms, "total_ms": _ms(started)},
            )
            log_event(db, "llm.ask", actor_user_id=actor.id, source_id=target.source_id,
                      duration_ms=_ms(started),
                      payload={"model": model_name, "attempts": attempts, "decision": "refuse"})
            db.commit()
            return out

        if decision != "sql":
            last_code, last_message = "LLM_BAD_FORMAT", "Модель не выбрала действие (sql/clarify/refuse)"
            if attempts < MAX_ATTEMPTS:
                messages = messages + [
                    {"role": "assistant", "content": content[:2000]},
                    {"role": "user", "content":
                        "Поле decision должно быть одним из: sql, clarify, refuse. Верни JSON заново."},
                ]
            continue

        sql = str(response.get("sql") or "").strip()
        sql_candidate = sql or None
        try:
            validated = sql_safety.validate_sql(
                sql, dialect=target.dialect, allowed_tables=target.allowed_tables,
                max_rows=lim.max_rows, extra_forbidden=extra_forbidden,
            )
        except sql_safety.SqlSafetyError as exc:
            validated = None
            last_code, last_message = exc.code, exc.message
            if attempts < MAX_ATTEMPTS:
                messages = messages + [
                    {"role": "assistant", "content": content[:2000]},
                    {"role": "user", "content":
                        f"SQL отклонён валидатором: {exc.message}. Исправь SQL с учётом правил и верни JSON заново."},
                ]
            continue

        try:
            res = sql_executor.execute_sql(target.kind, target.obj, validated.final_sql, lim)
        except AppError as exc:
            res = None
            last_code, last_message = exc.code, exc.message
            if exc.code in RETRYABLE_EXEC_CODES and attempts < MAX_ATTEMPTS:
                messages = messages + [
                    {"role": "assistant", "content": content[:2000]},
                    {"role": "user", "content":
                        _exec_retry_note(exc)},
                ]
                validated = None
                continue
            out = AskOut(
                status="error", question=payload.question, target=target_info,
                sql_candidate=sql_candidate, sql_final=validated.final_sql,
                error={"code": exc.code, "message": exc.message,
                       **({"details": exc.details} if getattr(exc, "details", None) else {})},
                llm={"model": model_name, "attempts": attempts, "duration_ms": llm_ms},
                durations={"llm_ms": llm_ms, "total_ms": _ms(started)},
            )
            log_event(db, "llm.ask", actor_user_id=actor.id, outcome="failure", error_code=exc.code,
                      source_id=target.source_id, duration_ms=_ms(started),
                      payload={"model": model_name, "attempts": attempts, "stage": "execute",
                               "sql": validated.final_sql[:4000],
                               "error_details": getattr(exc, "details", None)})
            db.commit()
            return out

        final_response = response
        break

    llm_info = {"model": model_name, "attempts": attempts, "duration_ms": llm_ms}

    if res is None:
        out = AskOut(
            status="error", question=payload.question, target=target_info,
            sql_candidate=sql_candidate,
            error={"code": last_code, "message": last_message},
            llm=llm_info, durations={"llm_ms": llm_ms, "total_ms": _ms(started)},
        )
        log_event(db, "llm.ask", actor_user_id=actor.id, outcome="failure", error_code=last_code,
                  source_id=target.source_id, duration_ms=_ms(started),
                  payload={"model": model_name, "attempts": attempts, "stage": "validate",
                           "sql": (sql_candidate or "")[:4000]})
        db.commit()
        return out

    rules = _resolve_rules(db, final_response.get("used_rules"))
    chart = _clean_chart(final_response.get("chart"), res.columns)
    total_ms = _ms(started)
    out = AskOut(
        status="ok", question=payload.question, target=target_info,
        answer=summarize_result(res.columns, res.rows, res.truncated),
        columns=res.columns, rows=res.rows, row_count=res.row_count,
        truncated=res.truncated, warnings=res.warnings,
        sql_candidate=sql_candidate, sql_final=res.sql, chart=chart, rules=rules,
        assumptions=_str_list(final_response.get("assumptions")),
        llm=llm_info,
        durations={"llm_ms": llm_ms, "sql_ms": res.duration_ms, "total_ms": total_ms},
    )
    log_event(db, "llm.ask", actor_user_id=actor.id, source_id=target.source_id,
              duration_ms=total_ms,
              payload={"model": model_name, "attempts": attempts, "rows": res.row_count,
                       "truncated": res.truncated, "llm_ms": llm_ms, "sql_ms": res.duration_ms,
                       "rules": [f"{r.kind}:{r.key}" for r in rules], "sql": res.sql[:4000]})
    db.commit()
    return out
