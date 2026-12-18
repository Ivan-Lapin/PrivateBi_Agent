"""Сборка контекста для LLM: метаданные выбранного источника + активная база знаний (ТЗ п. 10.2)."""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models import DataSource, Dataset, KbEntry, SourceObject

MAX_KB_CHARS = 9000


@dataclass
class AskTarget:
    kind: str          # "pg" | "duckdb"
    dialect: str       # "postgres" | "duckdb"
    name: str
    obj: object
    allowed_tables: set[str]
    source_id: uuid.UUID | None


def _dataset_slug(ds: Dataset) -> str:
    from app.services.sql_executor import dataset_table_name
    return dataset_table_name(ds)


def resolve_target(db: Session, target_type: str, target_id: uuid.UUID) -> AskTarget:
    if target_type == "source":
        ds = db.get(DataSource, target_id)
        if ds is None:
            raise AppError("NOT_FOUND", "Источник данных не найден", 404)
        rows = db.scalars(
            select(SourceObject).where(
                SourceObject.datasource_id == ds.id,
                SourceObject.removed_at.is_(None),
                SourceObject.is_enabled.is_(True),
            ).order_by(SourceObject.schema_name, SourceObject.object_name)
        ).all()
        if not rows:
            raise AppError("ASK_NO_ALLOWED_OBJECTS", "Для источника не выбрано ни одного разрешённого объекта", 409)
        allowed = {f"{o.schema_name}.{o.object_name}".lower() for o in rows}
        return AskTarget(kind="pg", dialect="postgres", name=ds.name, obj=ds,
                         allowed_tables=allowed, source_id=ds.id)

    ds = db.get(Dataset, target_id)
    if ds is None:
        raise AppError("NOT_FOUND", "Набор данных не найден", 404)
    if ds.status != "ready":
        raise AppError("DATASET_NOT_READY", "Набор данных не готов", 409)
    slug = _dataset_slug(ds).lower()
    return AskTarget(kind="duckdb", dialect="duckdb", name=ds.name, obj=ds,
                     allowed_tables={slug, f"main.{slug}"}, source_id=None)


def _pg_objects_section(db: Session, source_id: uuid.UUID) -> str:
    rows = db.scalars(
        select(SourceObject).where(
            SourceObject.datasource_id == source_id,
            SourceObject.removed_at.is_(None),
            SourceObject.is_enabled.is_(True),
        ).order_by(SourceObject.schema_name, SourceObject.object_name)
    ).all()
    lines: list[str] = []
    fk_lines: list[str] = []
    for o in rows:
        kind_ru = {"table": "таблица", "view": "представление",
                   "matview": "материализованное представление"}.get(o.object_type, o.object_type)
        lines.append(f"### {o.schema_name}.{o.object_name} ({kind_ru})")
        pk = set(o.primary_key or [])
        for c in (o.columns or []):
            flags = []
            if not c.get("is_nullable", True):
                flags.append("NOT NULL")
            if c.get("name") in pk:
                flags.append("PK")
            suffix = (", " + ", ".join(flags)) if flags else ""
            lines.append(f"- {c.get('name')}: {c.get('data_type', '')}{suffix}")
        for fk in (o.foreign_keys or []):
            cols = ", ".join(fk.get("columns") or [])
            ref_cols = ", ".join(fk.get("ref_columns") or [])
            fk_lines.append(
                f"- {o.schema_name}.{o.object_name}({cols}) -> "
                f"{fk.get('ref_schema')}.{fk.get('ref_table')}({ref_cols})"
            )
    text = "\n".join(lines)
    if fk_lines:
        text += "\n\nВнешние ключи:\n" + "\n".join(fk_lines)
    return text


def _dataset_section(ds: Dataset, slug: str) -> str:
    lines = [f"### {slug} (импортированный набор, таблица DuckDB)"]
    for c in (ds.columns or []):
        lines.append(f"- {c.get('name')}: {c.get('type', 'text')}")
    return "\n".join(lines)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9_]{3,}", (text or "").lower())}


def _fmt_entry(e: KbEntry) -> str:
    d = e.data or {}
    head = f"- [{e.kind}:{e.key}] «{e.title}»"
    if e.kind == "metric":
        parts = [str(d.get("description") or "")]
        if d.get("formula"):
            parts.append(f"формула: {d['formula']}")
        if d.get("sql"):
            parts.append(f"SQL: {d['sql']}")
        if d.get("unit"):
            parts.append(f"единица: {d['unit']}")
        if d.get("time_semantics"):
            parts.append(f"период: {d['time_semantics']}")
        if d.get("filters"):
            parts.append("фильтры: " + "; ".join(str(x) for x in d["filters"]))
        return head + ": " + ". ".join(p for p in parts if p)
    if e.kind == "business_term":
        parts = [str(d.get("definition") or "")]
        if d.get("synonyms"):
            parts.append("синонимы: " + ", ".join(str(x) for x in d["synonyms"]))
        if d.get("refs"):
            parts.append("ссылки: " + ", ".join(str(x) for x in d["refs"]))
        return head + ": " + ". ".join(p for p in parts if p)
    if e.kind == "business_rule":
        extra = f" (область: {d['scope']})" if d.get("scope") else ""
        return head + f": {d.get('rule', '')}{extra}"
    if e.kind == "restriction":
        text = head + ": запрещено — " + ", ".join(str(x) for x in (d.get("forbidden") or [])) + "."
        if d.get("exceptions"):
            text += " Исключения: " + ", ".join(str(x) for x in d["exceptions"]) + "."
        if d.get("reason"):
            text += f" Причина: {d['reason']}."
        return text
    if e.kind == "relationship":
        text = (head + f": {d.get('from_table')}({', '.join(d.get('from_columns') or [])}) -> "
                f"{d.get('to_table')}({', '.join(d.get('to_columns') or [])}), {d.get('relation_type')}")
        if d.get("confirmed") is False:
            text += ", НЕ подтверждено"
        return text
    if e.kind == "synonym":
        text = head + ": " + ", ".join(str(x) for x in (d.get("phrases") or []))
        if d.get("target"):
            text += f" -> {d['target']}"
        return text
    if e.kind == "column":
        parts = []
        if d.get("description"):
            parts.append(str(d["description"]))
        if d.get("unit"):
            parts.append(f"единица: {d['unit']}")
        if d.get("allowed_values"):
            parts.append("допустимые значения: " + ", ".join(str(x) for x in d["allowed_values"]))
        if d.get("sensitive"):
            parts.append("чувствительный")
        tail = (" — " + ", ".join(parts)) if parts else ""
        return head + f": {d.get('table')}.{d.get('column')}{tail}"
    if e.kind == "dataset":
        tail = f" — {d['description']}" if d.get("description") else ""
        return head + f": {d.get('object')}{tail}"
    return head


def _kb_section(db: Session, question: str) -> str:
    entries = db.scalars(
        select(KbEntry).where(KbEntry.status == "active").order_by(KbEntry.kind, KbEntry.key)
    ).all()
    if not entries:
        return ""
    tokens = _tokens(question)

    def score(e: KbEntry) -> int:
        blob = " ".join([e.title or "", e.key or "",
                         json.dumps(e.data or {}, ensure_ascii=False)]).lower()
        return sum(1 for t in tokens if t in blob)

    ranked = sorted(
        entries,
        key=lambda e: (0 if e.kind in ("restriction", "business_rule") else 1, -score(e), e.kind, e.key),
    )
    lines: list[str] = []
    total = 0
    for e in ranked:
        line = _fmt_entry(e)
        if total + len(line) > MAX_KB_CHARS:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def build_context(db: Session, target: AskTarget, question: str, history: str = "") -> str:
    if target.kind == "pg":
        header = (f"## Выбранный источник\nИмя: {target.name}\n"
                  f"Тип: PostgreSQL (диалект SQL: postgres)")
        objects = _pg_objects_section(db, target.source_id)
    else:
        slug = _dataset_slug(target.obj)
        header = (f"## Выбранный источник\nИмя: {target.name}\n"
                  f"Тип: импортированный набор (DuckDB, диалект SQL: duckdb)")
        objects = _dataset_section(target.obj, slug)

    parts = [
        header,
        "## Доступные объекты (используй ТОЛЬКО их и только их столбцы; "
        "если у таблицы указана схема — пиши schema.table)\n" + objects,
    ]
    kb = _kb_section(db, question)
    if kb:
        parts.append("## База знаний (активные определения)\n" + kb)
    if history:
        parts.append("## История текущего чата (предыдущие шаги; учитывай только однозначно релевантное)\n" + history)
    else:
        parts.append("## История текущего чата\n(пуста — это первый вопрос нового чата; предыдущего контекста нет; "
                     "если вопрос без контекста непонятен — верни decision = \"clarify\")")
    return "\n\n".join(parts)
