"""Автоматический выбор графика по структуре результата (ТЗ п. 12.2).

График строится только по фактическим данным выборки; тип и оси проверяются по столбцам.
"""
from __future__ import annotations

import re

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
MAX_POINTS = 200
CHART_TYPES = ("bar", "line", "pie", "table")


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_date(v) -> bool:
    return isinstance(v, str) and bool(_DATE_RE.match(v))


def _col_all(rows: list[list], idx: int, pred) -> bool:
    vals = [r[idx] for r in rows if idx < len(r) and r[idx] is not None]
    return bool(vals) and all(pred(v) for v in vals)


def auto_chart(columns: list[str], rows: list[list]) -> dict | None:
    if not rows or not columns:
        return None
    numeric = [c for i, c in enumerate(columns) if _col_all(rows, i, _is_number)]
    dates = [c for i, c in enumerate(columns) if _col_all(rows, i, _is_date)]
    texts = [c for c in columns if c not in numeric and c not in dates]
    if not numeric:
        return None
    if dates:
        return {"type": "line" if len(rows) >= 3 else "bar", "x": dates[0], "y": numeric[0]}
    if texts:
        return {"type": "bar", "x": texts[0], "y": numeric[0]}
    return None


def build_points(columns: list[str], rows: list[list], x: str, y: str) -> list[list]:
    if x not in columns or y not in columns:
        return []
    xi, yi = columns.index(x), columns.index(y)
    pts: list[list] = []
    for r in rows[:MAX_POINTS]:
        if xi < len(r) and yi < len(r):
            pts.append([r[xi], r[yi]])
    return pts


def finalize_chart(llm_chart, columns: list[str], rows: list[list]) -> dict | None:
    cand = None
    if isinstance(llm_chart, dict):
        ctype = str(llm_chart.get("type") or "")
        x, y = llm_chart.get("x"), llm_chart.get("y")
        if ctype in ("bar", "line", "pie") and x in columns and y in columns:
            cand = {"type": ctype, "x": x, "y": y}
    if cand is None:
        cand = auto_chart(columns, rows)
    if cand is None:
        return None
    pts = build_points(columns, rows, cand["x"], cand["y"])
    if not pts:
        return None
    return {"type": cand["type"], "x": cand["x"], "y": cand["y"],
            "points": pts, "total_points": len(rows)}
