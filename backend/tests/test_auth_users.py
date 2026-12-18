ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}


def _init_admin(client):
    r = client.post("/api/setup/init", json=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


def _login(client, email, password):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["db"] == "ok"


def test_setup_creates_admin_once(client):
    assert client.get("/api/setup/status").json() == {"needs_setup": True}
    data = _init_admin(client)
    assert data["roles"] == ["admin"]
    assert "manage_users" in data["permissions"]
    assert client.get("/api/setup/status").json() == {"needs_setup": False}
    assert client.post("/api/setup/init", json=ADMIN).status_code == 409


def test_weak_password_rejected(client):
    r = client.post("/api/setup/init", json={"email": "a@b.c", "password": "123", "full_name": "x"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "WEAK_PASSWORD"


def test_login_and_me(client):
    _init_admin(client)
    assert _login(client, ADMIN["email"], "wrong-password-1").status_code == 401
    assert _login(client, ADMIN["email"], ADMIN["password"]).status_code == 200
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == ADMIN["email"]


def test_requires_auth(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHENTICATED"


def test_admin_creates_business_user_who_cannot_manage_users(client):
    _init_admin(client)
    _login(client, ADMIN["email"], ADMIN["password"])

    r = client.post("/api/users", json={
        "email": "biz@example.com", "full_name": "Бизнес", "password": "Biz1nessPass!", "roles": ["business"],
    })
    assert r.status_code == 201, r.text
    user_id = r.json()["id"]

    client.post("/api/auth/logout")
    assert _login(client, "biz@example.com", "Biz1nessPass!").status_code == 200
    me = client.get("/api/auth/me").json()
    assert "ask" in me["permissions"]
    assert "edit_sql" in me["permissions"]
    assert "manage_users" not in me["permissions"]
    assert client.get("/api/users").status_code == 403
    assert client.patch(f"/api/users/{user_id}", json={"is_active": False}).status_code == 403


def test_last_admin_cannot_be_disabled(client):
    _init_admin(client)
    _login(client, ADMIN["email"], ADMIN["password"])
    admin_id = client.get("/api/auth/me").json()["id"]
    r = client.patch(f"/api/users/{admin_id}", json={"is_active": False})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "LAST_ADMIN"


def test_change_password(client):
    _init_admin(client)
    _login(client, ADMIN["email"], ADMIN["password"])
    r = client.post("/api/auth/change-password", json={
        "current_password": ADMIN["password"], "new_password": "N3wPassword!!",
    })
    assert r.status_code == 200
    client.post("/api/auth/logout")
    assert _login(client, ADMIN["email"], ADMIN["password"]).status_code == 401
    assert _login(client, ADMIN["email"], "N3wPassword!!").status_code == 200
