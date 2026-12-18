import io
import json

import pytest
from openpyxl import load_workbook

from app.models import AuditEvent
from app.services import llm
from app.services.settings import set_setting

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}
CSV = "region;amount\nМосква;100\nКазань;50\nМосква;200\n".encode("utf-8")
SLUG = "prodazhi_chat"
GOOD_SQL = f"SELECT region, sum(amount) AS total FROM {SLUG} GROUP BY region ORDER BY region"


def _login_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    r = client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.status_code == 200, r.text


def _put_llm(client):
    return client.put("/api/settings/llm", json={
        "provider": "ollama", "base_url": "http://llm.local:11434", "model": "test-model",
        "temperature": 0.1, "timeout_s": 60, "max_tokens": 1024, "is_active": True})


def _reply(**kw):
    base = {"decision": "sql", "sql": "", "result_description": "", "clarifying_question": "",
            "refusal_reason": "", "used_rules": [], "assumptions": [], "chart": None}
    base.update(kw)
    return json.dumps(base, ensure_ascii=False)


def _mock_chat(monkeypatch, replies):
    seq = list(replies)
    calls = []

    def fake(cfg, messages, max_tokens=None):
        calls.append(messages)
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, 25

    monkeypatch.setattr(llm, "chat_completion", fake)
    return calls


@pytest.fixture()
def llm_ready(client, monkeypatch):
    _login_admin(client)
    monkeypatch.setattr(llm, "list_models", lambda cfg: ["test-model"])
    monkeypatch.setattr(llm, "chat_completion", lambda cfg, messages, max_tokens=None: ("ok", 5))
    assert _put_llm(client).status_code == 200
    t = client.post("/api/settings/llm/test")
    assert t.status_code == 200 and t.json()["ok"] is True, t.text
    return True


def _make_dataset(client, name="Продажи чат"):
    up = client.post("/api/imports/upload",
                     files={"file": ("sales_chat.csv", CSV, "application/octet-stream")}).json()
    item = client.post(f"/api/imports/{up['upload_id']}/import",
                       json={"datasets": [{"name": name}]}).json()["results"][0]
    assert item["status"] == "ready", item
    return item["dataset_id"]


def _new_chat(client, did, title=None):
    body = {"target_type": "dataset", "target_id": did}
    if title:
        body["title"] = title
    r = client.post("/api/chats", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_chat_create_ask_list_rename_delete(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    chat = _new_chat(client, did)
    assert chat["title"] == "Новый чат" and chat["target_available"] is True and chat["messages"] == []
    cid = chat["id"]

    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    r = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"})
    assert r.status_code == 200, r.text
    msg = r.json()
    assert msg["seq"] == 1 and msg["status"] == "ok"
    assert msg["rows"] == [["Казань", 50.0], ["Москва", 300.0]]
    assert msg["sql_source"] == "model" and "_pbi_q" in msg["sql_final"]
    assert msg["chart"]["type"] == "bar" and msg["chart"]["points"] == [["Казань", 50.0], ["Москва", 300.0]]
    assert msg["sql_user"] is None and msg["meta"]["kb_snapshot"]["taken_at"]

    lst = client.get("/api/chats").json()
    assert len(lst) == 1 and lst[0]["message_count"] == 1 and lst[0]["title"] == "Сумма по регионам"

    detail = client.get(f"/api/chats/{cid}").json()
    assert len(detail["messages"]) == 1 and detail["title"] == "Сумма по регионам"

    r = client.patch(f"/api/chats/{cid}", json={"title": "Отчёт по выручке"})
    assert r.status_code == 200 and r.json()["title"] == "Отчёт по выручке"

    assert client.delete(f"/api/chats/{cid}").json() == {"status": "deleted"}
    assert client.get(f"/api/chats/{cid}").status_code == 404
    assert client.get("/api/chats").json() == []


def test_chat_isolation_and_business_edit_policy(client, llm_ready, monkeypatch, db_session):
    did = _make_dataset(client)
    admin_chat = _new_chat(client, did)
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    admin_msg = client.post(f"/api/chats/{admin_chat['id']}/messages",
                            json={"question": "Сумма по регионам"}).json()

    client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                    "password": "Biz1nessPass!", "roles": ["business"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"email": "biz@example.com",
                                                 "password": "Biz1nessPass!"}).status_code == 200

    assert client.get(f"/api/chats/{admin_chat['id']}").status_code == 404
    assert client.post(f"/api/chats/{admin_chat['id']}/messages",
                       json={"question": "Что-нибудь"}).status_code == 404
    assert client.get(f"/api/chats/{admin_chat['id']}/messages/{admin_msg['id']}/export?format=sql").status_code == 404
    assert client.get("/api/chats").json() == []

    own = _new_chat(client, did)
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    own_msg = client.post(f"/api/chats/{own['id']}/messages",
                          json={"question": "Сумма по регионам"}).json()
    assert own_msg["status"] == "ok"

    set_setting(db_session, "business_can_edit_sql", False)
    db_session.commit()
    deny = client.post(f"/api/chats/{own['id']}/messages/{own_msg['id']}/sql",
                       json={"sql": GOOD_SQL})
    assert deny.status_code == 403 and deny.json()["error"]["code"] == "FORBIDDEN"


def test_chat_followup_prompt_contains_history(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    calls = _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL), _reply(sql=GOOD_SQL)])

    assert client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()["status"] == "ok"
    r = client.post(f"/api/chats/{cid}/messages", json={"question": "А по месяцам?"})
    assert r.status_code == 200 and r.json()["seq"] == 2

    prompt2 = json.dumps(calls[1], ensure_ascii=False)
    assert "## История текущего чата" in prompt2
    assert "Сумма по регионам" in prompt2
    assert "А по месяцам?" in prompt2
    assert "SELECT region, sum(amount) AS total" in prompt2
    first_prompt = json.dumps(calls[0], ensure_ascii=False)
    assert "## История текущего чата (предыдущие шаги" not in first_prompt
    assert "(пуста" in first_prompt  # явная пометка: истории нет


def test_chat_manual_sql_edit_success(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    msg = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()

    edited = f"SELECT region, count(*) AS n FROM {SLUG} GROUP BY region ORDER BY region"
    r = client.post(f"/api/chats/{cid}/messages/{msg['id']}/sql", json={"sql": edited})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sql_source"] == "user" and body["sql_user"] == edited
    assert body["sql_candidate"] == msg["sql_candidate"]
    assert body["rows"] == [["Казань", 1], ["Москва", 2]]
    assert body["columns"] == ["region", "n"]
    assert body["status"] == "ok" and "_pbi_q" in body["sql_final"]
    assert body["chart"]["type"] == "bar" and body["answer"].startswith("Получено строк: 2")

    detail = client.get(f"/api/chats/{cid}").json()
    assert detail["messages"][0]["sql_user"] == edited


def test_chat_manual_sql_forbidden_keeps_message(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    msg = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()

    r = client.post(f"/api/chats/{cid}/messages/{msg['id']}/sql", json={"sql": f"DROP TABLE {SLUG}"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] in ("SQL_NOT_SELECT", "SQL_FORBIDDEN")

    r = client.post(f"/api/chats/{cid}/messages/{msg['id']}/sql",
                    json={"sql": "SELECT * FROM read_csv('/etc/passwd')"})
    assert r.status_code == 422

    after = client.get(f"/api/chats/{cid}").json()["messages"][0]
    assert after["sql_source"] == "model" and after["sql_user"] is None
    assert after["rows"] == [["Казань", 50.0], ["Москва", 300.0]]


def test_chat_rerun_creates_new_step(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL), _reply(sql=GOOD_SQL)])
    first = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()

    r = client.post(f"/api/chats/{cid}/messages/{first['id']}/rerun")
    assert r.status_code == 200, r.text
    second = r.json()
    assert second["seq"] == 2 and second["question"] == first["question"]
    assert second["id"] != first["id"] and second["status"] == "ok"
    assert len(client.get(f"/api/chats/{cid}").json()["messages"]) == 2


def test_chat_exports_sql_csv_xlsx_html(client, llm_ready, monkeypatch, db_session):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    msg = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()
    base = f"/api/chats/{cid}/messages/{msg['id']}/export"

    r = client.get(base, params={"format": "sql"})
    assert r.status_code == 200, r.text
    text = r.content.decode("utf-8")
    assert "PrivateBI Agent" in text and "ЛИМИТ" not in text
    assert "LIMIT 10001" in text and text.rstrip().endswith(";")
    assert "attachment" in r.headers["content-disposition"]
    assert "text/plain" not in r.headers["content-type"] or "sql" in r.headers["content-type"]

    r = client.get(base, params={"format": "csv"})
    assert r.status_code == 200
    assert r.content.startswith(b"\xef\xbb\xbf")
    lines = r.content.decode("utf-8-sig").splitlines()
    assert lines[0] == "region;total"
    rows_csv = [ln.split(";") for ln in lines[1:]]
    assert [rows_csv[0][0], float(rows_csv[0][1])] == ["Казань", 50.0]
    assert [rows_csv[1][0], float(rows_csv[1][1])] == ["Москва", 300.0]

    r = client.get(base, params={"format": "xlsx"})
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb.active
    assert ws["A1"].value == "region" and ws["B1"].value == "total"
    assert ws["A2"].value == "Казань" and ws["B2"].value == 50.0
    assert ws["A3"].value == "Москва" and ws["B3"].value == 300.0

    r = client.get(base, params={"format": "html"})
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    page = r.content.decode("utf-8")
    assert "<table" in page and "<svg" in page and "Сумма по регионам" in page
    assert "LIMIT 10001" in page

    events = db_session.query(AuditEvent).filter(AuditEvent.event_type == "export").all()
    assert len(events) == 4
    assert {e.payload.get("format") for e in events} == {"sql", "csv", "xlsx", "html"}


def test_chat_keeps_rules_and_kb_version_snapshot(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    kb = client.post("/api/kb", json={
        "kind": "metric", "key": "rev_chat", "title": "Выручка чат", "status": "active",
        "data": {"description": "Сумма amount", "formula": f"SUM({SLUG}.amount)"}})
    assert kb.status_code == 201, kb.text
    kb_id = kb.json()["id"]

    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL, used_rules=["metric:rev_chat", "metric:нет_такой"])])
    msg = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма выручки по регионам"}).json()
    assert msg["rules"] == [{"kind": "metric", "key": "rev_chat", "title": "Выручка чат", "version": 1}]
    snap = msg["meta"]["kb_snapshot"]
    assert snap["used"][0]["key"] == "rev_chat"
    assert any(e["key"] == "rev_chat" and e["version"] == 1 for e in snap["active_entries"])

    r = client.patch(f"/api/kb/{kb_id}", json={"title": "Выручка чат (v2)"})
    assert r.status_code == 200 and r.json()["version"] == 2

    again = client.get(f"/api/chats/{cid}").json()["messages"][0]
    assert again["rules"][0]["version"] == 1 and again["rules"][0]["title"] == "Выручка чат"


def test_deleted_dataset_invalidates_chat_target(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    msg = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()
    assert msg["status"] == "ok"

    assert client.delete(f"/api/datasets/{did}").status_code == 200

    detail = client.get(f"/api/chats/{cid}").json()
    assert detail["target_available"] is False
    assert detail["target_name"] == "Продажи чат" and len(detail["messages"]) == 1

    r = client.post(f"/api/chats/{cid}/messages", json={"question": "Ещё вопрос"})
    assert r.status_code == 404
    r2 = client.post(f"/api/chats/{cid}/messages/{msg['id']}/rerun")
    assert r2.status_code == 404


def test_chat_saves_error_message(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    _mock_chat(monkeypatch, [_reply(sql="SELECT * FROM secret_table"), _reply(sql="SELECT * FROM secret_table")])
    r = client.post(f"/api/chats/{cid}/messages", json={"question": "Что-то секретное"})
    assert r.status_code == 200, r.text
    msg = r.json()
    assert msg["status"] == "error" and msg["error"]["code"] == "SQL_TABLE_NOT_ALLOWED"
    assert msg["rows"] is None and msg["sql_candidate"] == "SELECT * FROM secret_table"

    detail = client.get(f"/api/chats/{cid}").json()
    assert detail["messages"][0]["status"] == "error"


def test_chat_rows_not_stored_blocks_table_exports(client, llm_ready, monkeypatch, db_session):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    set_setting(db_session, "chat_store_rows", False)
    db_session.commit()
    try:
        _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
        msg = client.post(f"/api/chats/{cid}/messages", json={"question": "Сумма по регионам"}).json()
        assert msg["status"] == "ok" and msg["rows"] is None and msg["row_count"] == 2

        base = f"/api/chats/{cid}/messages/{msg['id']}/export"
        r = client.get(base, params={"format": "csv"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "CHAT_ROWS_NOT_STORED"
        assert client.get(base, params={"format": "sql"}).status_code == 200
    finally:
        set_setting(db_session, "chat_store_rows", True)
        db_session.commit()


def test_new_chat_followup_without_history_is_clarified(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    cid = _new_chat(client, did)["id"]
    calls = _mock_chat(monkeypatch, [])
    r = client.post(f"/api/chats/{cid}/messages", json={"question": "А по месяцам?"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "clarify"
    assert "новый чат" in body["clarifying_question"]
    assert body["sql_final"] is None and body["rows"] is None
    assert calls == []  # модель не вызывалась
