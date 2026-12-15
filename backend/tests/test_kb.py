import json

import pytest
import yaml
from sqlalchemy import text

from app.core.config import get_settings

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}

TERM = {"kind": "business_term", "key": "revenue", "title": "Выручка", "status": "draft",
        "data": {"definition": "Сумма оплат клиентов за период", "synonyms": ["оборот"], "refs": []}}

DOC = {"schema_version": 1, "entries": [
    {"kind": "metric", "key": "avg_check", "title": "Средний чек", "status": "active",
     "data": {"description": "Средняя сумма заказа", "formula": "AVG(orders.amount)", "unit": "руб."}},
    {"kind": "business_rule", "key": "exclude_cancelled", "title": "Исключать отменённые", "status": "active",
     "data": {"rule": "Не учитывать заказы со статусом cancelled", "scope": "таблица orders"}},
    {"kind": "synonym", "key": "chek", "title": "Чек", "status": "active",
     "data": {"phrases": ["чек", "средний чек"], "target": "metric:avg_check"}},
]}


def _login_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    r = client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.status_code == 200, r.text


def _import(client, doc, fmt="json", preview=False):
    content = json.dumps(doc, ensure_ascii=False) if fmt == "json" else yaml.safe_dump(doc, allow_unicode=True)
    url = "/api/kb/import/preview" if preview else "/api/kb/import"
    return client.post(url, json={"format": fmt, "content": content})


def test_term_crud_revisions_and_search(client):
    _login_admin(client)
    r = client.post("/api/kb", json=TERM)
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["version"] == 1 and e["status"] == "draft" and e["needs_review"] is False

    r = client.patch(f"/api/kb/{e['id']}", json={"status": "active", "title": "Выручка (руб.)"})
    assert r.status_code == 200
    assert r.json()["version"] == 2 and r.json()["status"] == "active"

    revs = client.get(f"/api/kb/{e['id']}/revisions").json()
    assert [x["version"] for x in revs] == [2, 1]
    assert [x["action"] for x in revs] == ["updated", "created"]
    assert revs[0]["changed_by_email"] == ADMIN["email"]

    assert [x["key"] for x in client.get("/api/kb", params={"kind": "business_term"}).json()] == ["revenue"]
    assert [x["key"] for x in client.get("/api/kb", params={"q": "оборот"}).json()] == ["revenue"]
    assert client.get("/api/kb", params={"q": "нет-такого"}).json() == []


def test_validation_and_reference_integrity(client):
    _login_admin(client)
    bad_metric = {"kind": "metric", "key": "m1", "title": "Метрика", "data": {"description": "Без формулы"}}
    r = client.post("/api/kb", json=bad_metric)
    assert r.status_code == 422 and "formula" in r.text

    bad_term = {**TERM, "data": {"definition": "x", "refs": ["metric:missing"]}}
    r = client.post("/api/kb", json=bad_term)
    assert r.status_code == 422 and r.json()["error"]["code"] == "KB_REF_NOT_FOUND"

    assert client.post("/api/kb", json={**TERM, "key": "Bad Key!"}).status_code == 422
    assert client.post("/api/kb", json={**TERM, "kind": "unknown"}).status_code == 422

    assert client.post("/api/kb", json=TERM).status_code == 201
    assert client.post("/api/kb", json=TERM).status_code == 409
    metric = {"kind": "metric", "key": "revenue_sum", "title": "Сумма выручки",
              "data": {"description": "Сумма amount", "sql": "SUM(orders.amount)", "unit": "руб."}}
    assert client.post("/api/kb", json=metric).status_code == 201
    linked = {**TERM, "key": "revenue_linked", "data": {"definition": "x", "refs": ["metric:revenue_sum"]}}
    assert client.post("/api/kb", json=linked).status_code == 201


def test_import_preview_apply_and_export(client):
    _login_admin(client)
    p = _import(client, DOC, "yaml", preview=True).json()
    assert p["valid"] is True and len(p["added"]) == 3 and p["unchanged"] == 0
    assert client.get("/api/kb").json() == []  # предпросмотр ничего не меняет

    r = _import(client, DOC, "yaml")
    assert r.status_code == 200 and r.json()["created"] == 3

    p = _import(client, DOC, "json", preview=True).json()
    assert p["unchanged"] == 3 and p["added"] == [] and p["changed"] == []

    changed = json.loads(json.dumps(DOC))
    changed["entries"][0]["data"]["unit"] = "тыс. руб."
    p = _import(client, changed, preview=True).json()
    assert p["changed"] == [{"kind": "metric", "key": "avg_check", "title": "Средний чек", "fields": ["data"]}]

    doc = client.get("/api/kb/export", params={"format": "json"}).json()
    assert doc["schema_version"] == 1 and len(doc["entries"]) == 3
    assert yaml.safe_load(client.get("/api/kb/export", params={"format": "yaml"}).text)["entries"]


def test_import_atomic_and_schema_version(client):
    _login_admin(client)
    doc = {"schema_version": 1, "entries": [DOC["entries"][0],
           {"kind": "metric", "key": "broken", "title": "Сломанная", "data": {"description": "без формулы"}}]}
    r = _import(client, doc)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "IMPORT_VALIDATION_FAILED"
    assert err["details"][0]["key"] == "broken" and err["details"][0]["index"] == 1
    assert client.get("/api/kb").json() == []  # ничего не применено

    r = client.post("/api/kb/import/preview", json={"format": "json",
                    "content": json.dumps({"schema_version": 99, "entries": []})})
    assert r.status_code == 422 and r.json()["error"]["code"] == "SCHEMA_VERSION_UNSUPPORTED"


def test_archive_and_reference_protection(client):
    _login_admin(client)
    _import(client, DOC)
    metric = client.get("/api/kb", params={"kind": "metric"}).json()[0]
    r = client.delete(f"/api/kb/{metric['id']}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "KB_ENTRY_REFERENCED"

    rule = client.get("/api/kb", params={"kind": "business_rule"}).json()[0]
    r = client.delete(f"/api/kb/{rule['id']}")
    assert r.status_code == 200 and r.json()["status"] == "archived"
    assert client.get(f"/api/kb/{rule['id']}").json()["status"] == "archived"


@pytest.fixture()
def demo_schema(engine):
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS demo_kb CASCADE"))
        conn.execute(text("CREATE SCHEMA demo_kb"))
        conn.execute(text("CREATE TABLE demo_kb.orders (order_id int PRIMARY KEY, amount numeric(12,2) NOT NULL)"))
    yield "demo_kb"
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS demo_kb CASCADE"))


def test_schema_change_flags_needs_review(client, engine, demo_schema):
    _login_admin(client)
    s = get_settings()
    src = {"name": "KB Demo", "host": s.db_host, "port": s.db_port, "dbname": f"{s.db_name}_test",
           "username": s.db_user, "password": s.db_password, "ssl_mode": "disable", "connect_timeout": 5}
    sid = client.post("/api/sources", json=src).json()["id"]
    added = client.post(f"/api/sources/{sid}/introspect").json()["added"]
    # в тестовой БД, кроме demo_kb, есть и таблицы приложения (public.*) — проверяем вхождение
    assert "demo_kb.orders" in added

    r = client.post("/api/kb", json={"kind": "column", "key": "orders_amount", "title": "Сумма заказа",
                                     "status": "active",
                                     "data": {"table": "demo_kb.orders", "column": "amount",
                                              "data_type": "numeric(12,2)", "description": "Сумма заказа"}})
    assert r.status_code == 201, r.text
    entry_id = r.json()["id"]

    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE demo_kb.orders DROP COLUMN amount"))
    diff = client.post(f"/api/sources/{sid}/introspect").json()
    changed = {c["object"]: c["fields"] for c in diff["changed"]}
    assert changed.get("demo_kb.orders") == ["columns"] and diff["kb_flagged"] == 1

    assert client.get(f"/api/kb/{entry_id}").json()["needs_review"] is True
    flagged = client.get("/api/kb", params={"needs_review": True}).json()
    assert [e["key"] for e in flagged] == ["orders_amount"]


def test_business_user_cannot_edit_kb(client):
    _login_admin(client)
    client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                    "password": "Biz1nessPass!", "roles": ["business"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={
        "email": "biz@example.com", "password": "Biz1nessPass!"}).status_code == 200
    assert client.get("/api/kb").status_code == 200
    assert client.post("/api/kb", json=TERM).status_code == 403
    assert _import(client, DOC).status_code == 403
