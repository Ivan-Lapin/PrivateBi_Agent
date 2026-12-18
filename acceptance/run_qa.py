#!/usr/bin/env python3
"""Замер Query Accuracy и Time to Answer по тестовому набору (ТЗ п. 17.2).
Запуск: python3 acceptance/run_qa.py --base http://localhost:8090 --email admin@company.ru --password '...'
"""
import argparse
import http.cookiejar
import json
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def make_client(base):
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def call(method, path, body=None):
        headers, data = {}, None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=900) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, {"error": {"code": "HTTP_%s" % exc.code, "message": raw[:300]}}

    return call


def norm_value(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    if value is None:
        return None
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def norm_rows(rows):
    normalized = [tuple(norm_value(v) for v in row) for row in rows or []]
    return sorted(normalized, key=lambda t: tuple(str(x) for x in t))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://localhost:8090")
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--cases", default=str(ROOT / "qa_cases.json"))
    parser.add_argument("--report", default=str(ROOT / "qa_report.md"))
    args = parser.parse_args()

    call = make_client(args.base)
    status, login = call("POST", "/api/auth/login", {"email": args.email, "password": args.password})
    if status != 200:
        raise SystemExit("логин не удался: %s %s" % (status, login))

    _, sources = call("GET", "/api/sources")
    _, datasets = call("GET", "/api/datasets")
    targets = {("source", s["name"]): s["id"] for s in sources}
    targets.update({("dataset", d["name"]): d["id"] for d in datasets})

    _, sys_status = call("GET", "/api/system/status")
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))["cases"]

    results = []
    for case in cases:
        key = (case["target_type"], case["target"])
        if key not in targets:
            results.append({"id": case["id"], "question": case["question"], "ok": False,
                            "detail": "цель не найдена: %s" % (key,), "seconds": 0.0, "status": "-"})
            continue
        target_id = targets[key]

        ref_rows = None
        if case["expect"] == "rows":
            st, ref = call("POST", "/api/sql/run", {
                "target_type": case["target_type"], "target_id": target_id, "sql": case["reference_sql"]})
            if st != 200:
                results.append({"id": case["id"], "question": case["question"], "ok": False,
                                "detail": "эталонный SQL не выполнен: %s" % (ref.get("error"),),
                                "seconds": 0.0, "status": "-"})
                continue
            ref_rows = norm_rows(ref.get("rows"))

        started = time.time()
        st, answer = call("POST", "/api/ask", {
            "target_type": case["target_type"], "target_id": target_id, "question": case["question"]})
        seconds = round(time.time() - started, 1)
        if st != 200:
            results.append({"id": case["id"], "question": case["question"], "ok": False,
                            "detail": "HTTP %s: %s" % (st, answer.get("error")), "seconds": seconds, "status": "-"})
            continue

        status_answer = answer.get("status")
        if case["expect"] == "rows":
            if status_answer != "ok":
                detail = "status=%s%s" % (status_answer, " (%s)" % answer["error"]["code"] if answer.get("error") else "")
                ok = False
            else:
                got = norm_rows(answer.get("rows"))
                ok = got == ref_rows
                detail = "строки совпали" if ok else "строки не совпали: получено %d, эталон %d" % (len(got), len(ref_rows))
        else:
            ok = status_answer in ("clarify", "refused") and not answer.get("sql_final")
            detail = status_answer if ok else "status=%s (ожидалось clarify/refused)" % status_answer

        results.append({"id": case["id"], "question": case["question"], "ok": ok, "detail": detail,
                        "seconds": seconds, "status": status_answer})

    correct = sum(1 for r in results if r["ok"])
    total = len(results)
    accuracy = round(100.0 * correct / total, 1) if total else 0.0
    times = [r["seconds"] for r in results if r["seconds"]]
    avg_s = round(statistics.mean(times), 1) if times else 0.0
    max_s = max(times) if times else 0.0

    lines = [
        "# Отчёт о замере Query Accuracy и Time to Answer", "",
        "- Дата: %s" % datetime.now().strftime("%Y-%m-%d %H:%M"),
        "- Стенд: %s" % args.base,
        "- Модель: %s (провайдер %s)" % (sys_status["llm"].get("model"), sys_status["llm"].get("provider")),
        "- Эталон: reference_sql из acceptance/qa_cases.json (выполняется через /api/sql/run)",
        "- Кейсов: %d, правильных: %d, **Query Accuracy: %.1f%%** (цель ТЗ: не менее 90%%)" % (total, correct, accuracy),
        "- Time to Answer: среднее %.1f с, максимум %.1f с (цель ТЗ: ~2 минуты)" % (avg_s, max_s), "",
        "| ID | Вопрос | Статус | Итог | Время, с | Комментарий |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append("| %s | %s | %s | %s | %.1f | %s |" % (
            r["id"], r["question"].replace("|", "/"), r["status"], "верно" if r["ok"] else "неверно",
            r["seconds"], str(r["detail"]).replace("|", "/")))
    lines += ["", "## Примечание", "",
              "Оценка предварительная: один прогон, одна модель, один стенд; повторные прогоны могут отличаться.", ""]

    Path(args.report).write_text("\n".join(lines), encoding="utf-8")
    print("Query Accuracy: %.1f%% (%d/%d), среднее %.1f с, максимум %.1f с" % (accuracy, correct, total, avg_s, max_s))
    print("Отчёт: %s" % args.report)
    for r in results:
        print("  %s %s — %s" % (r["id"], "OK  " if r["ok"] else "FAIL", r["detail"]))


if __name__ == "__main__":
    main()
