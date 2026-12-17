import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.models import AuditEvent
from app.services.settings import set_setting

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}

CSV = (
    "region;amount\n"
    "Москва;100\n"
    "Казань;50\n"
    "Москва;200\n"
).encode("utf-8")


@pytest.fixture()
def sql_schema(engine):
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS demo_sql CASCADE"))
        conn.execute(text("CREATE SCHEMA demo_sql"))
        conn.execute(text(
            "CREATE TABLE demo_sql.orders (order_id int PRIMARY KEY, region text NOT NULL, "
            "amount numeric(12,2) NOT NULL)"))
        conn.execute(text(
            "INSERT INTO demo_sql.orders SELECT g, CASE WHEN g % 2 = 0 THEN 'Москва' ELSE 'Казань' END, "
            "g * 10 FROM generate_series(1, 5000) g"))
    yield "demo_sql"
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS demo_sql CASCADE"))


def _login_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    r = client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.status_code == 200, r.text


def _make_source(client, schema):
    s = get_settings()
    src = {"name": "SQL Demo", "host": s.db_host, "port": s.db_port, "dbname": f"{s.db_name}_test",
           "username": s.db_user, "password": s.db_password, "ssl_mode": "disable", "connect_timeout": 5}
    sid = client.post("/api/sources", json=src).json()["id"]
    client.post(f"/api/sources/{sid}/introspect")
    client.post(f"/api/sources/{sid}/objects/bulk", json={"schema_name": schema, "is_enabled": True})
    return sid


def test_sql_run_pg_returns_rows(client, sql_schema):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    r = client.post("/api/sql/run", json={
        "target_type": "source", "target_id": sid,
        "sql": "SELECT region, sum(amount) AS total FROM demo_sql.orders GROUP BY region ORDER BY region",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["columns"] == ["region", "total"]
    assert body["row_count"] == 2
    assert body["truncated"] is False
    assert body["rows"][0][0] == "Казань"
    assert isinstance(body["rows"][0][1], (int, float))
    assert "LIMIT 10001" in body["sql"]


def test_sql_blocks_ddl_and_db_untouched(client, sql_schema):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    r = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                          "sql": "DROP TABLE demo_sql.orders"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] in ("SQL_NOT_SELECT", "SQL_FORBIDDEN")

    ok = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                           "sql": "SELECT count(*) AS cnt FROM demo_sql.orders"})
    assert ok.status_code == 200
    assert ok.json()["rows"][0][0] == 5000


def test_sql_blocks_table_outside_allowlist_and_functions(client, sql_schema):
    _login_admin(client)
    sid = _make_source(client, sql_schema)

    r = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                          "sql": "SELECT * FROM public.users"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "SQL_TABLE_NOT_ALLOWED"

    r = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                          "sql": "SELECT pg_sleep(1)"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "SQL_FORBIDDEN"

    r = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                          "sql": "SELECT 1; SELECT 2"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "SQL_MULTIPLE_STATEMENTS"


def test_sql_timeout(client, sql_schema, db_session):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    set_setting(db_session, "sql_timeout_seconds", 1)
    db_session.commit()
    try:
        r = client.post("/api/sql/run", json={
            "target_type": "source", "target_id": sid,
            "sql": "SELECT count(*) FROM demo_sql.orders a, demo_sql.orders b, demo_sql.orders c",
        })
        assert r.status_code == 504, r.text
        assert r.json()["error"]["code"] == "SQL_TIMEOUT"
    finally:
        set_setting(db_session, "sql_timeout_seconds", 60)
        db_session.commit()


def test_sql_row_limit_truncated(client, sql_schema, db_session):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    set_setting(db_session, "sql_max_rows", 3)
    db_session.commit()
    try:
        r = client.post("/api/sql/run", json={
            "target_type": "source", "target_id": sid,
            "sql": "SELECT order_id FROM demo_sql.orders ORDER BY order_id",
        })
        body = r.json()
        assert body["row_count"] == 3 and body["truncated"] is True
        assert [row[0] for row in body["rows"]] == [1, 2, 3]
        assert "усечена" in body["warnings"][0]
    finally:
        set_setting(db_session, "sql_max_rows", 10000)
        db_session.commit()


def test_sql_too_many_queries(client, sql_schema, db_session):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    set_setting(db_session, "sql_max_concurrency", 0)
    db_session.commit()
    try:
        r = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                              "sql": "SELECT 1 AS one"})
        assert r.status_code == 429, r.text
        assert r.json()["error"]["code"] == "TOO_MANY_QUERIES"
    finally:
        set_setting(db_session, "sql_max_concurrency", 5)
        db_session.commit()


def test_sql_run_imported_dataset(client):
    _login_admin(client)
    up = client.post("/api/imports/upload",
                     files={"file": ("sales_sql.csv", CSV, "application/octet-stream")}).json()
    item = client.post(f"/api/imports/{up['upload_id']}/import",
                       json={"datasets": [{"name": "Продажи SQL"}]}).json()["results"][0]
    assert item["status"] == "ready", item
    did = item["dataset_id"]

    r = client.post("/api/sql/run", json={
        "target_type": "dataset", "target_id": did,
        "sql": "SELECT region, sum(amount) AS total FROM prodazhi_sql GROUP BY region ORDER BY region",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["columns"] == ["region", "total"]
    assert body["rows"] == [["Казань", 50.0], ["Москва", 300.0]]

    bad = client.post("/api/sql/run", json={"target_type": "dataset", "target_id": did,
                                            "sql": "DROP TABLE prodazhi_sql"})
    assert bad.status_code == 422


def test_sql_validate_endpoint(client, sql_schema):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    r = client.post("/api/sql/validate", json={"target_type": "source", "target_id": sid,
                                               "sql": "SELECT * FROM demo_sql.orders"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tables"] == ["demo_sql.orders"]
    assert body["limit"] == 10000
    assert "LIMIT 10001" in body["sql"]


def test_business_user_sql_permissions(client, sql_schema, db_session):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                    "password": "Biz1nessPass!", "roles": ["business"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={
        "email": "biz@example.com", "password": "Biz1nessPass!"}).status_code == 200

    ok = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                           "sql": "SELECT 1 AS one"})
    assert ok.status_code == 200, ok.text

    set_setting(db_session, "business_can_edit_sql", False)
    db_session.commit()
    deny = client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                             "sql": "SELECT 1 AS one"})
    assert deny.status_code == 403 and deny.json()["error"]["code"] == "FORBIDDEN"


def test_sql_run_is_audited(client, sql_schema, db_session):
    _login_admin(client)
    sid = _make_source(client, sql_schema)
    client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                      "sql": "SELECT 1 AS one"})
    client.post("/api/sql/run", json={"target_type": "source", "target_id": sid,
                                      "sql": "DROP TABLE demo_sql.orders"})
    rows = db_session.query(AuditEvent).filter(AuditEvent.event_type == "sql.run").all()
    outcomes = [(r.outcome, r.error_code) for r in rows]
    assert ("success", None) in outcomes
    assert any(o[0] == "failure" and o[1] in ("SQL_NOT_SELECT", "SQL_FORBIDDEN") for o in outcomes)
    assert any("SELECT 1 AS one" in (r.payload or {}).get("sql", "") for r in rows)
