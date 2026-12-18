"""База знаний: 8 типов сущностей, валидация, версии, импорт/экспорт YAML/JSON."""
from __future__ import annotations

import json
import re
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KbEntry, KbRevision

SCHEMA_VERSION = 1
KINDS = ("dataset", "column", "business_term", "relationship", "metric", "business_rule", "restriction", "synonym")
STATUSES = ("draft", "active", "archived")
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,127}$")


class ImportError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatasetData(_Base):
    source: str = Field(min_length=1)
    object: str = Field(min_length=1)
    description: str = ""


class ColumnData(_Base):
    table: str = Field(min_length=1)
    column: str = Field(min_length=1)
    data_type: str = ""
    description: str = ""
    unit: str = ""
    allowed_values: list[str] = []
    sensitive: bool = False


class BusinessTermData(_Base):
    definition: str = Field(min_length=1)
    synonyms: list[str] = []
    refs: list[str] = []


class RelationshipData(_Base):
    from_table: str = Field(min_length=1)
    to_table: str = Field(min_length=1)
    from_columns: list[str] = Field(min_length=1)
    to_columns: list[str] = Field(min_length=1)
    relation_type: Literal["one_to_one", "one_to_many", "many_to_one", "many_to_many"] = "many_to_one"
    direction: Literal["forward", "both"] = "forward"
    confirmed: bool = False

    @model_validator(mode="after")
    def _len(self):
        if len(self.from_columns) != len(self.to_columns):
            raise ValueError("from_columns и to_columns должны быть одной длины")
        return self


class MetricData(_Base):
    description: str = Field(min_length=1)
    formula: str = ""
    sql: str = ""
    unit: str = ""
    time_semantics: str = ""
    filters: list[str] = []
    owner: str = ""

    @model_validator(mode="after")
    def _expr(self):
        if not self.formula.strip() and not self.sql.strip():
            raise ValueError("нужна формула (formula) или одобренный SQL-фрагмент (sql)")
        return self


class BusinessRuleData(_Base):
    rule: str = Field(min_length=1)
    scope: str = ""


class RestrictionData(_Base):
    forbidden: list[str] = Field(min_length=1)
    exceptions: list[str] = []
    reason: str = ""


class SynonymData(_Base):
    phrases: list[str] = Field(min_length=1)
    target: str = ""


KIND_MODELS: dict[str, type[BaseModel]] = {
    "dataset": DatasetData, "column": ColumnData, "business_term": BusinessTermData,
    "relationship": RelationshipData, "metric": MetricData, "business_rule": BusinessRuleData,
    "restriction": RestrictionData, "synonym": SynonymData,
}


def _fmt(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e.get("loc", ()))
        msg = str(e.get("msg")).replace("Value error, ", "")
        out.append(f"{loc}: {msg}" if loc else msg)
    return out


def validate_data(kind: str, data: dict) -> tuple[dict, list[str]]:
    model = KIND_MODELS.get(kind)
    if model is None:
        return {}, [f"неизвестный тип сущности: {kind}"]
    try:
        return model.model_validate(data or {}).model_dump(), []
    except ValidationError as exc:
        return {}, _fmt(exc)


def collect_refs(data: dict) -> list[str]:
    refs = list(data.get("refs") or [])
    if data.get("target"):
        refs.append(str(data["target"]))
    return refs


def validate_refs(db: Session, refs: list[str], extra: set[tuple[str, str]] | None = None) -> list[str]:
    errors: list[str] = []
    for ref in refs:
        kind, _, key = str(ref).partition(":")
        if not key or kind not in KINDS:
            errors.append(f"ссылка «{ref}»: ожидается формат «тип:ключ», тип из {', '.join(KINDS)}")
            continue
        if extra and (kind, key) in extra:
            continue
        if db.scalar(select(KbEntry.id).where(KbEntry.kind == kind, KbEntry.key == key)) is None:
            errors.append(f"ссылка «{ref}» не найдена в базе знаний")
    return errors


def parse_document(content: str, fmt: str) -> dict:
    fmt = (fmt or "json").lower()
    if fmt == "json":
        try:
            doc = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ImportError("IMPORT_PARSE_FAILED", f"Некорректный JSON: ошибка в строке {exc.lineno}") from exc
    elif fmt == "yaml":
        try:
            doc = yaml.safe_load(content)
        except yaml.YAMLError as exc:
            raise ImportError("IMPORT_PARSE_FAILED", "Некорректный YAML: проверьте отступы и синтаксис") from exc
    else:
        raise ImportError("UNSUPPORTED_FORMAT", "Формат должен быть json или yaml")
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
        raise ImportError("IMPORT_PARSE_FAILED", "Документ должен содержать поле entries (список)")
    version = doc.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise ImportError("SCHEMA_VERSION_UNSUPPORTED",
                          f"Версия схемы {version} не поддерживается (поддерживается {SCHEMA_VERSION})")
    return doc


def validate_document(db: Session, doc: dict) -> tuple[list[dict], list[dict]]:
    raw_entries = doc.get("entries") or []
    doc_keys: set[tuple[str, str]] = set()
    for raw in raw_entries:
        if isinstance(raw, dict) and raw.get("kind") in KINDS and KEY_RE.match(str(raw.get("key", ""))):
            doc_keys.add((str(raw["kind"]), str(raw["key"])))

    entries: list[dict] = []
    errors: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for i, raw in enumerate(raw_entries):
        if not isinstance(raw, dict):
            errors.append({"index": i, "messages": ["элемент должен быть объектом"]})
            continue
        kind, key = str(raw.get("kind", "")), str(raw.get("key", ""))
        title, status = str(raw.get("title", "")).strip(), str(raw.get("status", "draft"))
        msgs: list[str] = []
        if kind not in KINDS:
            msgs.append(f"неизвестный тип сущности: {kind or '(пусто)'}")
        if not KEY_RE.match(key):
            msgs.append("ключ: строчные латинские буквы, цифры и «_», до 128 символов")
        if not title:
            msgs.append("не заполнено название (title)")
        if status not in STATUSES:
            msgs.append(f"статус должен быть одним из: {', '.join(STATUSES)}")
        if (kind, key) in seen:
            msgs.append("дубликат kind:key внутри документа")
        seen.add((kind, key))

        data: dict = {}
        data_ok = False
        if kind in KINDS:
            data, data_errors = validate_data(kind, raw.get("data") or {})
            if data_errors:
                msgs.extend(data_errors)
            else:
                data_ok = True
        if data_ok:
            msgs.extend(validate_refs(db, collect_refs(data), doc_keys))

        if msgs:
            errors.append({"index": i, "kind": kind, "key": key, "messages": msgs})
        else:
            entries.append({"kind": kind, "key": key, "title": title, "status": status, "data": data})
    return entries, errors


def _existing(db: Session) -> dict[tuple[str, str], KbEntry]:
    return {(e.kind, e.key): e for e in db.scalars(select(KbEntry)).all()}


def _changed_fields(cur: KbEntry, it: dict) -> list[str]:
    fields = []
    if cur.title != it["title"]:
        fields.append("title")
    if cur.status != it["status"]:
        fields.append("status")
    if (cur.data or {}) != it["data"]:
        fields.append("data")
    return fields


def build_diff(db: Session, entries: list[dict]) -> dict:
    existing = _existing(db)
    added, changed, unchanged = [], [], 0
    for it in entries:
        cur = existing.get((it["kind"], it["key"]))
        item = {"kind": it["kind"], "key": it["key"], "title": it["title"]}
        if cur is None:
            added.append(item)
            continue
        fields = _changed_fields(cur, it)
        if fields:
            changed.append({**item, "fields": fields})
        else:
            unchanged += 1
    return {"added": added, "changed": changed, "unchanged": unchanged}


def record_revision(db: Session, entry: KbEntry, action: str, actor_id, note: str = "") -> None:
    db.add(KbRevision(
        entry_id=entry.id, version=entry.version, action=action,
        snapshot={"kind": entry.kind, "key": entry.key, "title": entry.title,
                  "status": entry.status, "needs_review": entry.needs_review, "data": entry.data or {}},
        changed_by=actor_id, note=note[:500],
    ))


def apply_entries(db: Session, entries: list[dict], actor_id) -> dict:
    existing = _existing(db)
    created = updated = unchanged = 0
    for it in entries:
        cur = existing.get((it["kind"], it["key"]))
        if cur is None:
            cur = KbEntry(kind=it["kind"], key=it["key"], title=it["title"], status=it["status"],
                          data=it["data"], created_by=actor_id, updated_by=actor_id, version=1)
            db.add(cur)
            db.flush()
            record_revision(db, cur, "created", actor_id, note="импорт")
            created += 1
            continue
        fields = _changed_fields(cur, it)
        if not fields:
            unchanged += 1
            continue
        cur.title, cur.status, cur.data = it["title"], it["status"], it["data"]
        cur.updated_by = actor_id
        cur.version += 1
        if "data" in fields:
            cur.needs_review = False
        db.flush()
        record_revision(db, cur, "imported", actor_id, note="импорт: " + ", ".join(fields))
        updated += 1
    return {"created": created, "updated": updated, "unchanged": unchanged}


def export_document(db: Session) -> dict:
    rows = db.scalars(select(KbEntry).order_by(KbEntry.kind, KbEntry.key)).all()
    return {"schema_version": SCHEMA_VERSION, "entries": [
        {"kind": r.kind, "key": r.key, "title": r.title, "status": r.status, "data": r.data or {}}
        for r in rows]}


def dump_document(doc: dict, fmt: str) -> tuple[str, str]:
    if fmt == "yaml":
        return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), "application/x-yaml; charset=utf-8"
    return json.dumps(doc, ensure_ascii=False, indent=2), "application/json; charset=utf-8"


def entry_refs(entry: KbEntry) -> set[str]:
    d = entry.data or {}
    if entry.kind == "column":
        return {str(d["table"])} if d.get("table") else set()
    if entry.kind == "dataset":
        return {str(d["object"])} if d.get("object") else set()
    if entry.kind == "relationship":
        return {str(d[k]) for k in ("from_table", "to_table") if d.get(k)}
    return set()


def mark_needs_review(db: Session, objects: list[str]) -> int:
    targets = set(objects)
    if not targets:
        return 0
    flagged = 0
    for entry in db.scalars(select(KbEntry).where(KbEntry.status != "archived")).all():
        if entry_refs(entry) & targets and not entry.needs_review:
            entry.needs_review = True
            record_revision(db, entry, "flagged", None, note="изменилась схема источника")
            flagged += 1
    return flagged


def referencing_entries(db: Session, kind: str, key: str, exclude_id=None) -> list[KbEntry]:
    target = f"{kind}:{key}"
    out = []
    for e in db.scalars(select(KbEntry)).all():
        if exclude_id is not None and e.id == exclude_id:
            continue
        if target in collect_refs(e.data or {}):
            out.append(e)
    return out
