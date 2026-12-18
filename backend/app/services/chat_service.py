"""Чаты: история, контекст текущего чата, ручная правка SQL, экспорт (ТЗ п. 12–13, UC-05/06/08)."""
from __future__ import annotations

import csv
import datetime as dt
import html as html_lib
import io
import re
import uuid
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models import Chat, ChatMessage, DataSource, Dataset, KbEntry, User
from app.schemas.ask import AskIn, AskOut
from app.schemas.chats import ChatSummaryOut, MessageOut, RuleOut
from app.services import ask as ask_service
from app.services import charts, llm_context, sql_executor, sql_safety
from app.services.audit import log_event
from app.services.settings import get_setting


# ---- сериализация ----------------------------------------------------------

def target_available(db: Session, chat: Chat) -> bool:
    if chat.target_type == "dataset":
        ds = db.get(Dataset, chat.target_id)
        return ds is not None and ds.status == "ready"
    return db.get(DataSource, chat.target_id) is not None


def message_count(db: Session, chat_id: uuid.UUID) -> int:
    return int(db.scalar(select(func.count()).select_from(ChatMessage)
                         .where(ChatMessage.chat_id == chat_id)) or 0)


def summary_out(db: Session, chat: Chat) -> ChatSummaryOut:
    return ChatSummaryOut(
        id=chat.id, title=chat.title, target_type=chat.target_type, target_id=chat.target_id,
        target_name=chat.target_name, target_available=target_available(db, chat),
        created_at=chat.created_at, updated_at=chat.updated_at,
        last_activity_at=chat.last_activity_at, message_count=message_count(db, chat.id),
    )


def message_out(m: ChatMessage) -> MessageOut:
    rules = []
    for r in (m.rules or []):
        if isinstance(r, dict) and {"kind", "key", "title", "version"} <= set(r):
            rules.append(RuleOut(**r))
    return MessageOut(
        id=m.id, seq=m.seq, question=m.question, status=m.status, answer=m.answer,
        columns=m.columns, rows=m.rows, row_count=m.row_count, truncated=bool(m.truncated),
        warnings=m.warnings or [], sql_candidate=m.sql_candidate, sql_user=m.sql_user,
        sql_final=m.sql_final, sql_source=m.sql_source, chart=m.chart,
        rules=rules, assumptions=m.assumptions or [],
        clarifying_question=m.clarifying_question, refusal_reason=m.refusal_reason,
        error=m.error,
        llm={"model": m.llm_model, "attempts": m.llm_attempts, "duration_ms": m.llm_ms},
        durations={"llm_ms": m.llm_ms, "sql_ms": m.sql_ms, "total_ms": m.total_ms},
        meta={"target_type": m.target_type, "target_name": m.target_name, "dialect": m.dialect,
              "kb_snapshot": m.kb_snapshot or {}, "meta_snapshot": m.meta_snapshot or {}},
        created_at=m.created_at,
    )


# ---- чаты -------------------------------------------------------------------

def create_chat(db: Session, actor: User, target_type: str, target_id: uuid.UUID,
                title: str | None) -> Chat:
    target = llm_context.resolve_target(db, target_type, target_id)
    clean_title = (title or "").strip()[:200] or "Новый чат"
    chat = Chat(user_id=actor.id, title=clean_title, target_type=target_type,
                target_id=target_id, target_name=target.name, dialect=target.dialect)
    db.add(chat)
    db.flush()
    log_event(db, "chat.created", actor_user_id=actor.id, chat_id=chat.id,
              source_id=target.source_id,
              payload={"target_type": target_type, "target_name": target.name})
    db.commit()
    db.refresh(chat)
    return chat


def _next_seq(db: Session, chat_id: uuid.UUID) -> int:
    cur = db.scalar(select(func.coalesce(func.max(ChatMessage.seq), 0))
                    .where(ChatMessage.chat_id == chat_id))
    return int(cur or 0) + 1


def history_text(db: Session, chat: Chat) -> str:
    """Краткая история текущего чата для контекста уточнений (ТЗ п. 10.4)."""
    turns = int(get_setting(db, "chat_history_turns", 4))
    msgs = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.chat_id == chat.id, ChatMessage.status.in_(("ok", "clarify", "refused")))
        .order_by(ChatMessage.seq.desc()).limit(turns)
    ).all()
    lines: list[str] = []
    for m in reversed(msgs):
        if m.status == "ok":
            cols = ", ".join(m.columns or [])
            lines.append(
                f"- Вопрос: {m.question}\n"
                f"  SQL: {(m.sql_final or '').strip()}\n"
                f"  Столбцы результата: {cols}; строк: {m.row_count}"
            )
        elif m.status == "clarify":
            lines.append(f"- Вопрос: {m.question}\n  Задано уточнение: {m.clarifying_question}")
        else:
            lines.append(f"- Вопрос: {m.question}\n  Отказ: {m.refusal_reason}")
    return "\n".join(lines)


def _kb_snapshot(db: Session, used: list[dict]) -> dict:
    active = db.scalars(
        select(KbEntry).where(KbEntry.status == "active")
        .order_by(KbEntry.kind, KbEntry.key).limit(200)
    ).all()
    return {
        "taken_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "used": used,
        "active_entries": [{"kind": e.kind, "key": e.key, "version": e.version} for e in active],
    }


def _build_message(db: Session, chat: Chat, seq: int, question: str, out: AskOut, *,
                   sql_source: str = "model", sql_user: str | None = None) -> ChatMessage:
    store_rows = bool(get_setting(db, "chat_store_rows", True))
    rows = out.rows if store_rows else None
    chart = None
    if out.status == "ok" and out.columns and out.rows:
        chart = charts.finalize_chart(out.chart, out.columns, out.rows)
    rules = [r.model_dump() for r in out.rules]
    return ChatMessage(
        chat_id=chat.id, seq=seq, question=question, status=out.status, answer=out.answer,
        columns=out.columns or [], rows=rows, row_count=out.row_count,
        truncated=bool(out.truncated), warnings=out.warnings or [],
        sql_candidate=out.sql_candidate, sql_user=sql_user,
        sql_final=out.sql_final, sql_source=sql_source if out.sql_final else None,
        chart=chart, rules=rules, assumptions=out.assumptions or [],
        clarifying_question=out.clarifying_question, refusal_reason=out.refusal_reason,
        error=out.error, llm_model=(out.llm or {}).get("model"),
        llm_attempts=(out.llm or {}).get("attempts"),
        llm_ms=(out.durations or {}).get("llm_ms"), sql_ms=(out.durations or {}).get("sql_ms"),
        total_ms=(out.durations or {}).get("total_ms"),
        kb_snapshot=_kb_snapshot(db, rules),
        meta_snapshot={"target_name": chat.target_name, "dialect": chat.dialect},
        target_type=chat.target_type, target_id=chat.target_id,
        target_name=chat.target_name, dialect=chat.dialect,
    )


FOLLOWUP_RE = re.compile(
    r"^\s*(а|и)\b[^?]{0,80}?\b("
    r"по\s+(месяцам|неделям|дням|годам|кварталам|регионам|категориям|товарам|клиентам|менеджерам)"
    r"|то\s+же(\s+самое)?|так\s+же|аналогично|разбей|детализируй)",
    re.IGNORECASE,
)


def looks_like_followup(question: str) -> bool:
    """Вопрос похож на уточнение к предыдущему («А по месяцам?»)."""
    q = (question or "").strip()
    return bool(q) and len(q) <= 120 and bool(FOLLOWUP_RE.search(q))


def add_message(db: Session, actor: User, chat: Chat, question: str) -> ChatMessage:
    question = question.strip()
    seq = _next_seq(db, chat.id)

    if seq == 1 and looks_like_followup(question):
        # Уточнение без контекста в новом чате (UC-05): переспрашиваем, а не угадываем (ТЗ п. 17.2)
        now = dt.datetime.now(dt.timezone.utc)
        msg = ChatMessage(
            chat_id=chat.id, seq=seq, question=question, status="clarify",
            clarifying_question=("Это новый чат: предыдущего вопроса, к которому относится уточнение, нет. "
                                 "Уточните, пожалуйста, что именно нужно посчитать и в каком разрезе "
                                 "(например, по месяцам или по регионам)?"),
            kb_snapshot={"taken_at": now.isoformat(), "used": [], "active_entries": [],
                         "note": "вопрос не передан модели: уточнение до генерации"},
            meta_snapshot={"target_name": chat.target_name, "dialect": chat.dialect},
            target_type=chat.target_type, target_id=chat.target_id,
            target_name=chat.target_name, dialect=chat.dialect,
        )
        db.add(msg)
        chat.last_activity_at = now
        chat.updated_at = now
        if (chat.title or "") in ("", "Новый чат") and seq == 1:
            chat.title = question[:80]
        db.flush()
        log_event(db, "chat.message", actor_user_id=actor.id, chat_id=chat.id,
                  payload={"seq": seq, "status": "clarify", "reason": "followup_without_history"})
        db.commit()
        db.refresh(msg)
        return msg

    history = history_text(db, chat)
    out = ask_service.ask(
        db, actor,
        AskIn(target_type=chat.target_type, target_id=chat.target_id, question=question),
        history=history,
    )
    seq = _next_seq(db, chat.id)
    msg = _build_message(db, chat, seq, question, out)
    db.add(msg)
    now = dt.datetime.now(dt.timezone.utc)
    chat.last_activity_at = now
    chat.updated_at = now
    if (chat.title or "") in ("", "Новый чат") and seq == 1:
        chat.title = question[:80]
    db.flush()
    ok_statuses = ("ok", "clarify", "refused")
    log_event(db, "chat.message", actor_user_id=actor.id, chat_id=chat.id,
              outcome="success" if out.status in ok_statuses else "failure",
              error_code=(out.error or {}).get("code"),
              duration_ms=(out.durations or {}).get("total_ms"),
              payload={"seq": seq, "status": out.status, "rows": out.row_count,
                       "model": msg.llm_model, "attempts": msg.llm_attempts})
    db.commit()
    db.refresh(msg)
    return msg


# ---- ручная правка SQL (UC-06) ------------------------------------------------

def _limits(db: Session) -> sql_executor.SqlLimits:
    return sql_executor.SqlLimits(
        timeout_s=int(get_setting(db, "sql_timeout_seconds", 60)),
        max_rows=int(get_setting(db, "sql_max_rows", 10000)),
        max_result_mb=int(get_setting(db, "sql_max_result_mb", 20)),
        max_concurrency=int(get_setting(db, "sql_max_concurrency", 5)),
    )


def _extra_forbidden(db: Session) -> frozenset[str]:
    raw = get_setting(db, "sql_forbidden_functions", []) or []
    return frozenset(str(x).strip().lower() for x in raw if str(x).strip())


def edit_sql(db: Session, actor: User, chat: Chat, msg: ChatMessage, sql: str) -> ChatMessage:
    target = llm_context.resolve_target(db, chat.target_type, chat.target_id)
    lim = _limits(db)
    clean_sql = sql.strip()

    try:
        validated = sql_safety.validate_sql(
            clean_sql, dialect=target.dialect, allowed_tables=target.allowed_tables,
            max_rows=lim.max_rows, extra_forbidden=_extra_forbidden(db),
        )
    except sql_safety.SqlSafetyError as exc:
        log_event(db, "chat.sql_edit", actor_user_id=actor.id, chat_id=chat.id, outcome="failure",
                  error_code=exc.code, payload={"seq": msg.seq, "sql": clean_sql[:4000]})
        db.commit()
        raise AppError(exc.code, exc.message, 422) from exc

    try:
        res = sql_executor.execute_sql(target.kind, target.obj, validated.final_sql, lim)
    except AppError as exc:
        log_event(db, "chat.sql_edit", actor_user_id=actor.id, chat_id=chat.id, outcome="failure",
                  error_code=exc.code, payload={"seq": msg.seq, "sql": validated.final_sql[:4000]})
        db.commit()
        raise

    store_rows = bool(get_setting(db, "chat_store_rows", True))
    msg.sql_user = clean_sql
    msg.sql_source = "user"
    msg.sql_final = res.sql
    msg.status = "ok"
    msg.answer = ask_service.summarize_result(res.columns, res.rows, res.truncated)
    msg.columns = res.columns
    msg.rows = res.rows if store_rows else None
    msg.row_count = res.row_count
    msg.truncated = res.truncated
    msg.warnings = res.warnings
    msg.chart = charts.finalize_chart(None, res.columns, res.rows) if res.rows else None
    msg.error = None
    msg.assumptions = []
    msg.refusal_reason = None
    msg.clarifying_question = None
    msg.sql_ms = res.duration_ms
    chat.last_activity_at = dt.datetime.now(dt.timezone.utc)
    db.flush()
    log_event(db, "chat.sql_edit", actor_user_id=actor.id, chat_id=chat.id,
              duration_ms=res.duration_ms,
              payload={"seq": msg.seq, "sql": res.sql[:4000], "rows": res.row_count})
    db.commit()
    db.refresh(msg)
    return msg


# ---- экспорт (UC-08) ----------------------------------------------------------

def _require_exportable(msg: ChatMessage, need_rows: bool) -> None:
    if msg.status != "ok" or not msg.sql_final:
        raise AppError("EXPORT_NOT_AVAILABLE", "Экспорт доступен только для успешно выполненного запроса", 409)
    if need_rows and msg.rows is None:
        raise AppError("CHAT_ROWS_NOT_STORED", "Строки результата не сохранены (политика хранения чата)", 409)


def export_sql(msg: ChatMessage) -> tuple[bytes, str, str]:
    _require_exportable(msg, need_rows=False)
    src_kind = "PostgreSQL" if msg.dialect == "postgres" else "импортированный набор (DuckDB)"
    sql_type = "сгенерирован моделью" if msg.sql_source != "user" else "отредактирован пользователем"
    comment = (
        "-- PrivateBI Agent: фактически выполненный SQL\n"
        f"-- Источник: {msg.target_name} ({src_kind})\n"
        f"-- Время выполнения: {msg.created_at.isoformat()}\n"
        f"-- Модель: {msg.llm_model or '—'}\n"
        f"-- SQL: {sql_type}\n"
        f"-- Результат: строк {msg.row_count}; "
        f"{'выборка усечена по лимиту' if msg.truncated else 'выборка полная'}\n\n"
        f"{msg.sql_final.rstrip().rstrip(';')};\n"
    )
    return comment.encode("utf-8"), "application/sql; charset=utf-8", f"privatebi_answer_{msg.seq}.sql"


def export_csv(msg: ChatMessage) -> tuple[bytes, str, str]:
    _require_exportable(msg, need_rows=True)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(msg.columns or [])
    for row in (msg.rows or []):
        writer.writerow(["" if v is None else v for v in row])
    return ("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", f"privatebi_answer_{msg.seq}.csv"


def export_xlsx(msg: ChatMessage) -> tuple[bytes, str, str]:
    _require_exportable(msg, need_rows=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Результат"
    ws.append(msg.columns or [])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for row in (msg.rows or []):
        ws.append([v for v in row])
    for idx, col in enumerate(msg.columns or [], start=1):
        width = max(12, min(40, len(str(col)) + 4))
        ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = width
    buf = io.BytesIO()
    wb.save(buf)
    media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return buf.getvalue(), media, f"privatebi_answer_{msg.seq}.xlsx"


def _svg_chart(chart: dict | None, width: int = 680, height: int = 260) -> str:
    if not chart:
        return ""
    pts = chart.get("points") or []
    ys: list[float] = []
    for p in pts:
        try:
            ys.append(float(p[1]))
        except (TypeError, ValueError, IndexError):
            ys.append(0.0)
    if not pts or not ys:
        return ""
    maxv = max(ys) or 1.0
    pad_l, pad_b, pad_t = 40, 30, 15
    plot_w = width - pad_l - 10
    plot_h = height - pad_b - pad_t
    n = max(len(pts), 1)
    if chart.get("type") == "line":
        step = plot_w / max(n - 1, 1)
        coords = []
        for i, y in enumerate(ys):
            x = pad_l + i * step
            yy = pad_t + plot_h - (y / maxv) * plot_h
            coords.append(f"{x:.1f},{yy:.1f}")
        body = f'<polyline fill="none" stroke="#2563eb" stroke-width="2" points="{" ".join(coords)}"/>'
    else:
        gap = plot_w / n
        bw = max(gap * 0.7, 2)
        bars = []
        for i, y in enumerate(ys):
            h = (y / maxv) * plot_h
            x = pad_l + i * gap + (gap - bw) / 2
            yy = pad_t + plot_h - h
            bars.append(f'<rect x="{x:.1f}" y="{yy:.1f}" width="{bw:.1f}" height="{h:.1f}" fill="#2563eb"/>')
        body = "".join(bars)
    axis = (f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{width - 10}" y2="{pad_t + plot_h}" stroke="#888"/>'
            f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="#888"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'role="img" aria-label="chart">{axis}{body}</svg>')


def export_html(msg: ChatMessage) -> tuple[bytes, str, str]:
    _require_exportable(msg, need_rows=False)
    esc = html_lib.escape
    rows = msg.rows or []
    cols = msg.columns or []
    table_head = "".join(f"<th>{esc(str(c))}</th>" for c in cols)
    body_rows = []
    for row in rows[:1000]:
        cells = "".join(f"<td>{esc('—' if v is None else str(v))}</td>" for v in row)
        body_rows.append(f"<tr>{cells}</tr>")
    table = (f'<table><thead><tr>{table_head}</tr></thead>'
             f'<tbody>{"".join(body_rows)}</tbody></table>') if cols else ""
    chart_html = f'<div class="chart">{_svg_chart(msg.chart)}</div>' if msg.chart else ""
    rules_html = ""
    if msg.rules:
        items = "".join(
            f"<li>{esc(str(r.get('kind')))}:{esc(str(r.get('key')))} — {esc(str(r.get('title')))} "
            f"(версия {r.get('version')})</li>" for r in msg.rules if isinstance(r, dict)
        )
        rules_html = f"<h2>Использованные правила</h2><ul>{items}</ul>"
    warnings_html = "".join(f"<li>{esc(str(w))}</li>" for w in (msg.warnings or []))
    if warnings_html:
        warnings_html = f"<h2>Предупреждения</h2><ul>{warnings_html}</ul>"
    doc = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>PrivateBI Agent — ответ {msg.seq}</title>
<style>
body{{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:32px;color:#1f2937}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:24px}}
.q{{background:#f3f4f6;padding:12px 16px;border-radius:8px}}
pre{{background:#f9fafb;padding:12px;border:1px solid #e5e7eb;border-radius:8px;white-space:pre-wrap}}
table{{border-collapse:collapse;margin-top:8px}} th,td{{border:1px solid #d1d5db;padding:4px 10px;font-size:13px}}
th{{background:#f3f4f6}} .meta{{color:#6b7280;font-size:12px;margin-top:24px}}
</style></head><body>
<h1>PrivateBI Agent — ответ</h1>
<p class="q"><b>Вопрос:</b> {esc(msg.question)}</p>
<h2>Ответ</h2><p>{esc(msg.answer or '')}</p>
{chart_html}
<h2>Таблица</h2>{table}
{warnings_html}
{rules_html}
<h2>Фактически выполненный SQL</h2><pre>{esc(msg.sql_final)}</pre>
<p class="meta">Источник: {esc(msg.target_name)} · модель: {esc(msg.llm_model or '—')} ·
строк: {msg.row_count} · сформировано {esc(dt.datetime.now().isoformat(timespec='seconds'))}</p>
</body></html>"""
    return doc.encode("utf-8"), "text/html; charset=utf-8", f"privatebi_answer_{msg.seq}.html"
