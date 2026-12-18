import uuid

import pytest
from sqlalchemy import text

from app.core.config import get_settings

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}


@pytest.fixture()
def demo_schema(engine):
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS demo_sales CASCADE"))
        conn.execute(text("CREATE SCHEMA demo_sales"))
        conn.execute(text("""
            CREATE TABLE demo_sales.customers (
                customer_id integer PRIMARY KEY,
                name text NOT NULL,
                region text
            )
        """))
        conn.execute(text("""
            CREATE TABLE demo_sales.orders (
                order_id integer PRIMARY KEY,
                customer_id integer NOT NULL REFERENCES demo_sales.customers(customer_id),
                amount numeric(12,2) NOT NULL,
                created_at timestamptz NOT NULL
            )
        """))
        conn.execute(text("""
            CREATE VIEW demo_sales.v_order_totals AS
            SELECT customer_id, sum(amount) AS total
            FROM demo_sales.orders GROUP BY customer_id
        """))
    yield "demo_sales"
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS demo_sales CASCADE"))


def _login_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    r = client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.status_code == 200, r.text


def _conn_payload(**over):
    s = get_settings()
    data = {
        "host": s.db_host,
        "port": s.db_port,
        "dbname": f"{s.db_name}_test",
        "username": s.db_user,
        "password": s.db_password,
        "ssl_mode": "disable",
        "connect_timeout": 5,
    }
    data.update(over)
    return data


def _create_source(client, name="Demo"):
    r = client.post("/api/sources", json={"name": name, **_conn_payload()})
    assert r.status_code == 201, r.text
    return r.json()


def test_connection_check_ok(client):
    _login_admin(client)
    r = client.post("/api/sources/test", json=_conn_payload())
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["code"] == "SOURCE_OK"


def test_connection_check_wrong_password(client):
    _login_admin(client)
    r = client.post("/api/sources/test", json=_conn_payload(
        username="no_such_user", password="wrong-pass-123"))
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is False
    assert body["code"] == "AUTH_FAILED"
    assert "wrong-pass-123" not in str(body)


def test_connection_check_unknown_database(client):
    _login_admin(client)
    r = client.post("/api/sources/test", json=_conn_payload(dbname="no_such_db_xyz"))
    assert r.json()["ok"] is False
    assert r.json()["code"] == "DATABASE_NOT_FOUND"


def test_connection_check_refused(client):
    _login_admin(client)
    r = client.post("/api/sources/test", json=_conn_payload(host="127.0.0.1", port=1))
    assert r.json()["ok"] is False
    assert r.json()["code"] in {"CONNECTION_REFUSED", "CONNECTION_FAILED"}


def test_create_source_encrypts_password(client, db_session):
    _login_admin(client)
    body = _create_source(client)
    assert body["last_check_ok"] is True
    assert "password" not in body and "password_enc" not in body

    from app.models import DataSource
    row = db_session.get(DataSource, uuid.UUID(body["id"]))
    raw = get_settings().db_password
    assert row.password_enc != raw
    assert raw not in row.password_enc


def test_introspect_reads_columns_keys_and_relations(client, demo_schema):
    _login_admin(client)
    sid = _create_source(client)["id"]
    r = client.post(f"/api/sources/{sid}/introspect")
    assert r.status_code == 200, r.text
    body = r.json()
    assert f"{demo_schema}.customers" in body["added"]
    assert f"{demo_schema}.orders" in body["added"]
    assert f"{demo_schema}.v_order_totals" in body["added"]
    assert body["removed"] == []

    objects = client.get(f"/api/sources/{sid}/objects", params={"schema": demo_schema}).json()
    by_name = {o["object_name"]: o for o in objects}
    assert set(by_name) == {"customers", "orders", "v_order_totals"}

    orders = by_name["orders"]
    assert orders["object_type"] == "table"
    assert orders["primary_key"] == ["order_id"]
    assert {c["name"] for c in orders["columns"]} == {
        "order_id", "customer_id", "amount", "created_at"}
    assert all(not c["is_nullable"] for c in orders["columns"])
    fk = orders["foreign_keys"][0]
    assert fk["columns"] == ["customer_id"]
    assert fk["ref_table"] == "customers" and fk["ref_schema"] == demo_schema

    view = by_name["v_order_totals"]
    assert view["object_type"] == "view"
    assert view["is_enabled"] is False  # по умолчанию объекты не разрешены


def test_toggle_and_bulk_enable_with_schema_summary(client, demo_schema):
    _login_admin(client)
    sid = _create_source(client)["id"]
    client.post(f"/api/sources/{sid}/introspect")

    objects = client.get(f"/api/sources/{sid}/objects", params={"schema": demo_schema}).json()
    customers = next(o for o in objects if o["object_name"] == "customers")

    r = client.patch(f"/api/sources/{sid}/objects/{customers['id']}", json={"is_enabled": True})
    assert r.status_code == 200 and r.json()["is_enabled"] is True

    r = client.post(f"/api/sources/{sid}/objects/bulk",
                    json={"schema_name": demo_schema, "is_enabled": True})
    assert r.status_code == 200 and r.json()["updated"] == 3

    schemas = client.get(f"/api/sources/{sid}/schemas").json()
    row = next(s for s in schemas if s["schema_name"] == demo_schema)
    assert row["objects_total"] == 3 and row["objects_enabled"] == 3


def test_refresh_marks_removed_and_changed(client, engine, demo_schema):
    _login_admin(client)
    sid = _create_source(client)["id"]
    client.post(f"/api/sources/{sid}/introspect")
    client.post(f"/api/sources/{sid}/objects/bulk",
                json={"schema_name": demo_schema, "is_enabled": True})

    with engine.begin() as conn:
        conn.execute(text(f"DROP VIEW {demo_schema}.v_order_totals"))
        conn.execute(text(f"ALTER TABLE {demo_schema}.orders ADD COLUMN comment text"))

    body = client.post(f"/api/sources/{sid}/introspect").json()
    assert f"{demo_schema}.v_order_totals" in body["removed"]
    changed = {c["object"]: c["fields"] for c in body["changed"]}
    assert "columns" in changed[f"{demo_schema}.orders"]

    active = client.get(f"/api/sources/{sid}/objects", params={"schema": demo_schema}).json()
    assert "v_order_totals" not in {o["object_name"] for o in active}

    all_objects = client.get(f"/api/sources/{sid}/objects",
                             params={"schema": demo_schema, "include_removed": True}).json()
    removed = next(o for o in all_objects if o["object_name"] == "v_order_totals")
    assert removed["removed"] is True and removed["is_enabled"] is False


def test_business_user_cannot_manage_sources(client, demo_schema):
    _login_admin(client)
    sid = _create_source(client)["id"]
    client.post(f"/api/sources/{sid}/introspect")
    client.post(f"/api/sources/{sid}/objects/bulk",
                json={"schema_name": demo_schema, "is_enabled": True})

    client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                    "password": "Biz1nessPass!", "roles": ["business"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={
        "email": "biz@example.com", "password": "Biz1nessPass!"}).status_code == 200

    r = client.get("/api/sources")
    assert r.status_code == 200
    assert [s["name"] for s in r.json()] == ["Demo"]
    assert "host" not in r.json()[0]

    assert client.post("/api/sources", json={"name": "Hack", **_conn_payload()}).status_code == 403
    assert client.post(f"/api/sources/{sid}/introspect").status_code == 403
