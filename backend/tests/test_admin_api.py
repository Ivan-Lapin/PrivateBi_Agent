import json

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}


def _login(client, email, password):
    client.post("/api/auth/logout")
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text


def _init_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    _login(client, ADMIN["email"], ADMIN["password"])


def _add_business(client):
    r = client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                        "password": "Biz1nessPass!", "roles": ["business"]})
    assert r.status_code == 201, r.text


def test_audit_list_and_filters_admin_only(client):
    _init_admin(client)
    client.post("/api/auth/login", json={"email": ADMIN["email"], "password": "wrong-password-1"})

    r = client.get("/api/audit", params={"limit": 50})
    assert r.status_code == 200, r.text
    events = r.json()
    assert any(e["event_type"] == "setup.init" for e in events)
    assert any(e["event_type"] == "auth.login" and e["outcome"] == "failure" for e in events)

    failed = client.get("/api/audit", params={"outcome": "failure"}).json()
    assert failed and all(e["outcome"] == "failure" for e in failed)
    assert any(e["error_code"] == "AUTH_INVALID_CREDENTIALS" for e in failed)

    auth_events = client.get("/api/audit", params={"event_type": "auth.login"}).json()
    assert auth_events and all(e["event_type"] == "auth.login" for e in auth_events)

    dumped = json.dumps(events, ensure_ascii=False)
    assert "wrong-password-1" not in dumped and ADMIN["password"] not in dumped

    _add_business(client)
    _login(client, "biz@example.com", "Biz1nessPass!")
    assert client.get("/api/audit").status_code == 403


def test_system_settings_get_put_and_validation(client):
    _init_admin(client)
    r = client.get("/api/system/settings")
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["sql_timeout_seconds"] == 60 and s["sql_max_rows"] == 10000
    assert s["import_max_rows"] == 200000 and s["sql_max_concurrency"] == 5
    assert s["business_can_edit_sql"] is True and s["chat_store_rows"] is True

    r = client.put("/api/system/settings",
                   json={"sql_timeout_seconds": 30, "chat_history_turns": 2, "chat_store_rows": False})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sql_timeout_seconds"] == 30 and body["chat_history_turns"] == 2
    assert body["chat_store_rows"] is False

    for bad_payload in ({"sql_timeout_seconds": 0}, {"unknown_key": 1},
                        {"business_can_edit_sql": "yes"}, {"sql_max_rows": -5}):
        bad = client.put("/api/system/settings", json=bad_payload)
        assert bad.status_code == 422, bad_payload
        assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

    client.post("/api/users", json={"email": "an@example.com", "full_name": "Аналитик",
                                    "password": "An4lystPass!", "roles": ["analyst"]})
    _login(client, "an@example.com", "An4lystPass!")
    assert client.get("/api/system/settings").status_code == 403
    assert client.put("/api/system/settings", json={"sql_max_rows": 100}).status_code == 403


def test_business_can_edit_sql_toggle(client):
    _init_admin(client)
    _add_business(client)
    _login(client, "biz@example.com", "Biz1nessPass!")
    assert "edit_sql" in client.get("/api/auth/me").json()["permissions"]

    _login(client, ADMIN["email"], ADMIN["password"])
    r = client.put("/api/system/settings", json={"business_can_edit_sql": False})
    assert r.status_code == 200

    _login(client, "biz@example.com", "Biz1nessPass!")
    assert "edit_sql" not in client.get("/api/auth/me").json()["permissions"]


def test_system_status(client):
    _init_admin(client)
    r = client.get("/api/system/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["db"] == "ok" and body["counts"]["users"] == 1
    assert body["counts"]["sources"] == 0 and body["llm"]["configured"] is False

    _add_business(client)
    _login(client, "biz@example.com", "Biz1nessPass!")
    assert client.get("/api/system/status").status_code == 403
