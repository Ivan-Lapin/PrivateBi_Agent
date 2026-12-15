"""Чтение CSV/XLSX, определение типов и запись Parquet для импортированных наборов.

Импортированные данные не записываются в PostgreSQL: они хранятся в Parquet-файлах
в каталоге данных приложения (PBI_DATA_DIR), запросы к ним выполняются через DuckDB.
"""
from __future__ import annotations

import csv
import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import load_workbook

TYPES = ("text", "integer", "number", "boolean", "date", "timestamp")
STATS_ROWS = 5000
INFER_SAMPLE = 500
MAX_ERROR_DETAILS = 5000
CSV_DELIMITERS = (";", ",", "\t", "|")

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e",
    "ю": "yu", "я": "ya",
}


class TabularError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PreviewResult:
    columns: list[dict]
    rows: list[list[str]]
    total_rows: int
    sampled_rows: int
    warnings: list[str]
    sheets: list[dict]
    encoding: str | None
    delimiter: str | None
    sheet: str | None


@dataclass
class ImportResult:
    rows_loaded: int
    rows_rejected: int
    rows_skipped_empty: int
    duplicates: int
    columns: list[dict]
    warnings: list[str] = field(default_factory=list)
    parquet_size_bytes: int = 0
    has_error_report: bool = False


def transliterate(text: str) -> str:
    return "".join(TRANSLIT.get(ch, ch) for ch in text.lower())


def normalize_columns(names: list[str]) -> list[str]:
    result: list[str] = []
    for i, raw in enumerate(names):
        base = transliterate(str(raw).strip())
        base = re.sub(r"[^a-z0-9]+", "_", base).strip("_")
        if not base:
            base = f"column_{i + 1}"
        if base[0].isdigit():
            base = f"col_{base}"
        result.append(base)
    return _make_unique(result)


def _make_unique(names: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    out: list[str] = []
    for name in names:
        if name not in counts:
            counts[name] = 1
            out.append(name)
            continue
        counts[name] += 1
        candidate = f"{name}_{counts[name]}"
        while candidate in counts:
            counts[name] += 1
            candidate = f"{name}_{counts[name]}"
        counts[candidate] = 1
        out.append(candidate)
    return out


# ---- определение формата CSV -------------------------------------------------

def detect_csv_dialect(path: Path) -> tuple[str, str]:
    """Возвращает (кодировка, разделитель), определённые по началу файла."""
    with path.open("rb") as fh:
        raw = fh.read(65536)
    text = None
    encoding = "utf-8"
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            text = raw.decode(enc)
            encoding = enc
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("cp1251", errors="replace")
        encoding = "cp1251"
    first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
    counts = {d: first_line.count(d) for d in CSV_DELIMITERS}
    best = max(counts.values()) if counts else 0
    delimiter = max(counts, key=counts.get) if best > 0 else ","
    return encoding, delimiter


def _read_csv(path: Path, encoding: str, delimiter: str, limit: int | None = None) -> list[list[str]]:
    if not delimiter or len(delimiter) != 1:
        raise TabularError("INVALID_DELIMITER", "Разделитель должен состоять из одного символа")
    rows: list[list[str]] = []
    with open(path, "r", encoding=encoding, newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        for row in reader:
            rows.append([str(c) for c in row])
            if limit and len(rows) >= limit:
                break
    return rows


def first_row_columns(path: Path, encoding: str, delimiter: str) -> int:
    rows = _read_csv(path, encoding, delimiter, limit=1)
    return len(rows[0]) if rows else 0


def _count_csv_rows(path: Path, header: bool) -> int:
    total = 0
    with open(path, "rb") as fh:
        for line in fh:
            if line.strip():
                total += 1
    return max(total - (1 if header else 0), 0)


# ---- чтение XLSX (только вычисленные значения, формулы не исполняются) ------

def list_sheets(path: Path) -> list[dict]:
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise TabularError(
            "INVALID_XLSX", "Не удалось открыть файл XLSX: файл повреждён или не является книгой Excel"
        ) from exc
    try:
        return [
            {"name": name, "estimated_rows": int(wb[name].max_row or 0),
             "estimated_columns": int(wb[name].max_column or 0)}
            for name in wb.sheetnames
        ]
    finally:
        wb.close()


def _cell_to_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None).isoformat(sep=" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value).strip()


def _read_xlsx(path: Path, sheet: str, limit: int | None = None) -> tuple[list[list[str]], int]:
    try:
        wb_v = load_workbook(path, read_only=True, data_only=True)
        wb_f = load_workbook(path, read_only=True, data_only=False)
    except Exception as exc:  # noqa: BLE001
        raise TabularError(
            "INVALID_XLSX", "Не удалось открыть файл XLSX: файл повреждён или не является книгой Excel"
        ) from exc
    try:
        if sheet not in wb_v.sheetnames:
            raise TabularError("SHEET_NOT_FOUND", f"Лист «{sheet}» не найден в файле")
        rows: list[list[str]] = []
        formula_missing = 0
        for row_v, row_f in zip(wb_v[sheet].iter_rows(values_only=True), wb_f[sheet].iter_rows(values_only=True)):
            cells: list[str] = []
            for v, f in zip(row_v, row_f):
                if isinstance(f, str) and f.startswith("=") and v is None:
                    formula_missing += 1
                cells.append(_cell_to_str(v))
            rows.append(cells)
            if limit and len(rows) >= limit:
                break
        return rows, formula_missing
    finally:
        wb_v.close()
        wb_f.close()


# ---- типы -------------------------------------------------------------------

_INT_RE = re.compile(r"^[+-]?\d+$")


def coerce_value(value: str, type_: str) -> tuple[object, str | None]:
    v = str(value).strip()
    if v == "":
        return None, None
    if type_ == "text":
        return v, None
    if type_ == "integer":
        s = v.replace(" ", "").replace("\u00a0", "")
        if _INT_RE.match(s):
            return int(s), None
        return None, "не целое число"
    if type_ == "number":
        s = v.replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            return float(s), None
        except ValueError:
            return None, "не число"
    if type_ == "boolean":
        low = v.lower()
        if low in ("true", "да", "yes", "1", "истина"):
            return True, None
        if low in ("false", "нет", "no", "0", "ложь"):
            return False, None
        return None, "не логическое значение"
    if type_ == "date":
        for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d"):
            try:
                return dt.datetime.strptime(v, fmt).date(), None
            except ValueError:
                continue
        try:
            return dt.datetime.fromisoformat(v).date(), None
        except ValueError:
            return None, "не дата"
    if type_ == "timestamp":
        for fmt in ("%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y %H:%M"):
            try:
                return dt.datetime.strptime(v, fmt), None
            except ValueError:
                continue
        try:
            return dt.datetime.fromisoformat(v).replace(tzinfo=None), None
        except ValueError:
            return None, "не дата-время"
    raise TabularError("INVALID_TYPE", f"Неизвестный тип столбца: {type_}")


def infer_type(values: list[str]) -> str:
    non_empty = [str(v).strip() for v in values if str(v).strip() != ""][:INFER_SAMPLE]
    if not non_empty:
        return "text"
    for candidate in ("integer", "number", "boolean", "date", "timestamp"):
        if all(coerce_value(v, candidate)[1] is None for v in non_empty):
            return candidate
    return "text"


def _to_arrow(values: list, type_: str) -> pa.Array:
    if type_ == "integer":
        return pa.array(values, type=pa.int64())
    if type_ == "number":
        return pa.array(values, type=pa.float64())
    if type_ == "boolean":
        return pa.array(values, type=pa.bool_())
    if type_ == "date":
        return pa.array(values, type=pa.date32())
    if type_ == "timestamp":
        return pa.array(values, type=pa.timestamp("us"))
    return pa.array(values, type=pa.string())


# ---- предпросмотр -----------------------------------------------------------

def preview(path: Path, fmt: str, *, sheet: str | None = None, encoding: str | None = None,
            delimiter: str | None = None, header: bool = True, rows_limit: int = 20) -> PreviewResult:
    warnings: list[str] = []
    sheets: list[dict] = []
    out_encoding: str | None = None
    out_delimiter: str | None = None

    if fmt == "csv":
        detected_encoding, detected_delimiter = detect_csv_dialect(path)
        out_encoding = encoding or detected_encoding
        out_delimiter = delimiter or detected_delimiter
        raw_rows = _read_csv(path, out_encoding, out_delimiter, limit=STATS_ROWS + (1 if header else 0))
        total_rows = _count_csv_rows(path, header)
        out_sheet = None
    else:
        sheets = list_sheets(path)
        names = [s["name"] for s in sheets]
        out_sheet = sheet or names[0]
        if out_sheet not in names:
            raise TabularError("SHEET_NOT_FOUND", f"Лист «{out_sheet}» не найден в файле")
        raw_rows, formula_missing = _read_xlsx(path, out_sheet, limit=STATS_ROWS + (1 if header else 0))
        if formula_missing:
            warnings.append(
                f"Ячеек с формулами без сохранённого значения: {formula_missing}. "
                "Они показаны как пустые; формулы не исполняются."
            )
        meta = next(s for s in sheets if s["name"] == out_sheet)
        total_rows = max(int(meta.get("estimated_rows") or 0) - (1 if header else 0), 0)

    non_empty = [r for r in raw_rows if any(str(c).strip() for c in r)]
    if not non_empty:
        raise TabularError("EMPTY_FILE", "Файл не содержит данных")

    if header:
        source_names = [str(c).strip() for c in non_empty[0]]
        data_rows = non_empty[1:]
    else:
        width = len(non_empty[0])
        source_names = [f"column_{i + 1}" for i in range(width)]
        data_rows = non_empty

    if not source_names:
        raise TabularError("EMPTY_FILE", "Не удалось определить столбцы файла")

    normalized = normalize_columns(source_names)
    columns_out: list[dict] = []
    for idx, src in enumerate(source_names):
        values = [str(row[idx]) if idx < len(row) else "" for row in data_rows]
        filled = [v.strip() for v in values if v.strip()]
        samples: list[str] = []
        for v in filled:
            if v not in samples:
                samples.append(v)
            if len(samples) == 5:
                break
        columns_out.append({
            "source_name": src,
            "name": normalized[idx],
            "inferred_type": infer_type(filled[:INFER_SAMPLE]),
            "null_count": len(values) - len(filled),
            "sample_values": samples,
        })

    preview_rows = [[str(c) for c in row] for row in data_rows[:rows_limit]]
    return PreviewResult(columns=columns_out, rows=preview_rows, total_rows=total_rows,
                         sampled_rows=len(data_rows), warnings=warnings, sheets=sheets,
                         encoding=out_encoding, delimiter=out_delimiter, sheet=out_sheet)


# ---- импорт -----------------------------------------------------------------

def _infer_for_pos(data: list, pos: int) -> str:
    sample: list[str] = []
    for _, row in data[:INFER_SAMPLE + 50]:
        if pos < len(row):
            v = str(row[pos]).strip()
            if v:
                sample.append(v)
    return infer_type(sample[:INFER_SAMPLE])


def import_table(path: Path, fmt: str, *, sheet: str | None = None, encoding: str | None = None,
                 delimiter: str | None = None, header: bool = True, column_specs: list | None = None,
                 out_parquet: Path, out_errors: Path, max_rows: int, max_columns: int) -> ImportResult:
    warnings: list[str] = []

    if fmt == "csv":
        detected_encoding, detected_delimiter = detect_csv_dialect(path)
        raw_rows = _read_csv(path, encoding or detected_encoding, delimiter or detected_delimiter)
        sheet = None
    else:
        sheets = list_sheets(path)
        names = [s["name"] for s in sheets]
        sheet = sheet or names[0]
        if sheet not in names:
            raise TabularError("SHEET_NOT_FOUND", f"Лист «{sheet}» не найден в файле")
        raw_rows, formula_missing = _read_xlsx(path, sheet)
        if formula_missing:
            warnings.append(
                f"Ячеек с формулами без сохранённого значения: {formula_missing}. "
                "Они записаны как пустые; формулы не исполняются."
            )

    indexed = [(i + 1, row) for i, row in enumerate(raw_rows) if any(str(c).strip() for c in row)]
    skipped_empty = len(raw_rows) - len(indexed)
    if not indexed:
        raise TabularError("EMPTY_FILE", "Файл не содержит данных")

    if header:
        source_names = [str(c).strip() for c in indexed[0][1]]
        data = indexed[1:]
    else:
        data = indexed
        lens = Counter(len(row) for _, row in data[:1000])
        width = lens.most_common(1)[0][0] if lens else 0
        source_names = [f"column_{i + 1}" for i in range(width)]

    if not data:
        raise TabularError("NO_DATA_ROWS", "В файле нет строк данных — только заголовок")
    expected = len(source_names)
    if expected == 0:
        raise TabularError("EMPTY_FILE", "Не удалось определить столбцы файла")
    if expected > max_columns:
        raise TabularError("COLUMN_LIMIT_EXCEEDED",
                           f"В файле {expected} столбцов — больше лимита {max_columns} столбцов")
    if len(data) > max_rows:
        raise TabularError("ROW_LIMIT_EXCEEDED",
                           f"В файле {len(data)} строк данных — больше лимита {max_rows} строк")

    default_names = normalize_columns(
        [nm if nm else f"column_{i + 1}" for i, nm in enumerate(source_names)]
    )

    columns: list[tuple[int, str, str]] = []
    if column_specs:
        source_pos: dict[str, int] = {}
        for i, nm in enumerate(source_names):
            source_pos.setdefault(nm, i)
        used: set[int] = set()
        for spec in column_specs:
            if spec.source not in source_pos:
                raise TabularError("UNKNOWN_COLUMN", f"Столбец «{spec.source}» не найден в файле")
            pos = source_pos[spec.source]
            if pos in used:
                raise TabularError("DUPLICATE_COLUMN", f"Столбец «{spec.source}» указан больше одного раза")
            used.add(pos)
        custom_names = [
            normalize_columns([spec.name])[0] if spec.name else default_names[source_pos[spec.source]]
            for spec in column_specs
        ]
        custom_names = _make_unique(custom_names)
        for spec, name in zip(column_specs, custom_names):
            pos = source_pos[spec.source]
            columns.append((pos, name, spec.type or _infer_for_pos(data, pos)))
    else:
        for pos in range(expected):
            columns.append((pos, default_names[pos], _infer_for_pos(data, pos)))

    out_cols: list[list] = [[] for _ in columns]
    null_counts = [0] * len(columns)
    errors: list[tuple] = []
    rejected_total = 0
    padded = 0
    duplicates = 0
    seen: set[tuple] = set()

    for row_no, row in data:
        if len(row) > expected:
            rejected_total += 1
            if len(errors) < MAX_ERROR_DETAILS:
                errors.append((row_no, "", "",
                               f"несовпадение числа полей: ожидалось {expected}, получено {len(row)}"))
            continue
        if len(row) < expected:
            row = list(row) + [""] * (expected - len(row))
            padded += 1
        values: list[object] = []
        row_errors: list[tuple[str, str, str]] = []
        for idx, name, type_ in columns:
            raw = str(row[idx]) if idx < len(row) else ""
            val, err = coerce_value(raw, type_)
            if err is not None:
                row_errors.append((name, raw, err))
            values.append(val)
        if row_errors:
            rejected_total += 1
            for name, raw, err in row_errors[:5]:
                if len(errors) < MAX_ERROR_DETAILS:
                    errors.append((row_no, name, raw[:200], err))
            continue
        key = tuple("" if v is None else str(v) for v in values)
        if key in seen:
            duplicates += 1
        else:
            seen.add(key)
        for i, v in enumerate(values):
            if v is None:
                null_counts[i] += 1
            out_cols[i].append(v)

    loaded = len(out_cols[0]) if out_cols else 0
    if loaded == 0:
        raise TabularError("NO_VALID_ROWS",
                           "Ни одна строка не прошла проверку типов — проверьте типы столбцов и содержимое файла")

    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    arrays = [_to_arrow(out_cols[i], columns[i][2]) for i in range(len(columns))]
    table = pa.Table.from_arrays(arrays, names=[c[1] for c in columns])
    pq.write_table(table, out_parquet, compression="zstd")
    parquet_size = out_parquet.stat().st_size

    columns_meta = [
        {
            "name": name,
            "source_name": source_names[idx] if idx < len(source_names) else "",
            "type": type_,
            "ordinal": pos + 1,
            "null_count": null_counts[pos],
            "nullable": null_counts[pos] > 0,
        }
        for pos, (idx, name, type_) in enumerate(columns)
    ]

    has_report = bool(errors)
    if has_report:
        out_errors.parent.mkdir(parents=True, exist_ok=True)
        with open(out_errors, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["row_number", "column", "value", "reason"])
            writer.writerows(errors)

    if padded:
        warnings.append(f"Строк с недостающим числом полей (дополнены пустыми значениями): {padded}")
    if duplicates:
        warnings.append(f"Обнаружено дубликатов строк: {duplicates}. Дубликаты сохранены как есть.")
    if rejected_total > len(errors):
        warnings.append(f"Отчёт об ошибках содержит первые {len(errors)} записей из {rejected_total}")

    return ImportResult(rows_loaded=loaded, rows_rejected=rejected_total,
                        rows_skipped_empty=skipped_empty, duplicates=duplicates,
                        columns=columns_meta, warnings=warnings,
                        parquet_size_bytes=parquet_size, has_error_report=has_report)
