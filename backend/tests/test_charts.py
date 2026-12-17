from app.services.charts import auto_chart, finalize_chart


def test_auto_chart_bar_for_category_and_metric():
    cols = ["region", "total"]
    rows = [["Казань", 50.0], ["Москва", 300.0]]
    assert auto_chart(cols, rows) == {"type": "bar", "x": "region", "y": "total"}


def test_auto_chart_line_for_date_and_metric():
    cols = ["month", "revenue"]
    rows = [["2025-01-01", 10.0], ["2025-02-01", 12.0], ["2025-03-01", 15.0]]
    assert auto_chart(cols, rows) == {"type": "line", "x": "month", "y": "revenue"}
    assert auto_chart(cols, rows[:2]) == {"type": "bar", "x": "month", "y": "revenue"}


def test_auto_chart_none_for_two_metrics_or_single_column():
    assert auto_chart(["a", "b"], [[1, 2], [3, 4]]) is None
    assert auto_chart(["total"], [[1], [2]]) is None
    assert auto_chart(["region", "total"], [["Москва", None], ["Казань", None]]) is None
    assert auto_chart([], []) is None


def test_finalize_uses_valid_llm_chart_with_data_points():
    cols = ["month", "revenue"]
    rows = [["2025-01-01", 10.0], ["2025-02-01", 12.0], ["2025-03-01", 15.0]]
    res = finalize_chart({"type": "pie", "x": "month", "y": "revenue"}, cols, rows)
    assert res["type"] == "pie"
    assert res["x"] == "month" and res["y"] == "revenue"
    assert res["points"] == rows and res["total_points"] == 3


def test_finalize_falls_back_to_auto_for_invalid_llm_chart():
    cols = ["region", "total"]
    rows = [["Казань", 50.0], ["Москва", 300.0]]
    bad = finalize_chart({"type": "bar", "x": "region", "y": "нет_такого"}, cols, rows)
    assert bad["type"] == "bar" and bad["x"] == "region" and bad["y"] == "total"
    assert bad["points"] == rows
    tbl = finalize_chart({"type": "table"}, cols, rows)
    assert tbl["type"] == "bar"
    assert finalize_chart("не словарь", cols, rows)["type"] == "bar"
    assert finalize_chart({"type": "bar", "x": "region", "y": "total"}, ["a", "b"], [[1, 2]]) is None
