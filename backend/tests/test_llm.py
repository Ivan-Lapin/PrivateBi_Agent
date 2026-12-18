import json

import pytest

from app.models import AppSetting, AuditEvent
from app.services import llm

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}

CSV = "region;amount\nМосква;100\nКазань;50\nМосква;200\n".encode("utf-8")
SLUG = "prodazhi_llm"
GOOD_SQL = f"SELECT region, sum(amount) AS total FROM {SLUG} GROUP BY region ORDER BY region"


def _login_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    r = client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.status_code == 200, r.text


def _put_llm(client, **over):
    body = {"provider": "ollama", "base_url": "http://llm.local:11434", "model": "test-model",
            "temperature": 0.1, "timeout_s": 60, "max_tokens": 1024, "is_active": True}
    body.update(over)
    return client.put("/api/settings/llm", json=body)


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


def _make_dataset(client, name="Продажи LLM"):
    up = client.post("/api/imports/upload",
                     files={"file": ("sales_llm.csv", CSV, "application/octet-stream")}).json()
    item = client.post(f"/api/imports/{up['upload_id']}/import",
                       json={"datasets": [{"name": name}]}).json()["results"][0]
    assert item["status"] == "ready", item
    return item["dataset_id"]


@pytest.fixture()
def llm_ready(client, monkeypatch):
    _login_admin(client)
    monkeypatch.setattr(llm, "list_models", lambda cfg: ["test-model"])
    monkeypatch.setattr(llm, "chat_completion", lambda cfg, messages, max_tokens=None: ("ok", 5))
    r = _put_llm(client)
    assert r.status_code == 200, r.text
    t = client.post("/api/settings/llm/test")
    assert t.status_code == 200 and t.json()["ok"] is True, t.text
    return r.json()


def test_llm_config_admin_only_and_key_hidden(client, db_session):
    _login_admin(client)
    r = _put_llm(client, api_key="secret-llm-key")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_api_key"] is True and body["configured"] is True
    assert "api_key" not in body and "secret-llm-key" not in r.text

    row = db_session.get(AppSetting, "llm_config")
    assert row is not None
    assert "secret-llm-key" not in json.dumps(row.value, ensure_ascii=False)
    assert row.value["v"]["api_key_enc"]

    g = client.get("/api/settings/llm")
    assert g.status_code == 200 and g.json()["has_api_key"] is True
    assert "secret-llm-key" not in g.text

    client.post("/api/users", json={"email": "an@example.com", "full_name": "Аналитик",
                                    "password": "An4lystPass!", "roles": ["analyst"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"email": "an@example.com", "password": "An4lystPass!"}).status_code == 200
    assert client.put("/api/settings/llm", json={"provider": "ollama", "base_url": "http://x:1",
                                                 "model": "m"}).status_code == 403
    assert client.get("/api/settings/llm").status_code == 403
    assert client.post("/api/settings/llm/test").status_code == 403


def test_llm_connection_test_ok(client, monkeypatch):
    _login_admin(client)
    monkeypatch.setattr(llm, "list_models", lambda cfg: ["test-model"])
    monkeypatch.setattr(llm, "chat_completion", lambda cfg, messages, max_tokens=None: ("ok", 5))
    assert _put_llm(client).status_code == 200
    r = client.post("/api/settings/llm/test")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["code"] == "LLM_OK" and body["models"] == ["test-model"]
    g = client.get("/api/settings/llm").json()
    assert g["last_test_ok"] is True and g["last_test_code"] == "LLM_OK"


def test_llm_connection_test_unavailable(client, monkeypatch):
    _login_admin(client)

    def boom(cfg):
        raise llm.LlmError("LLM_UNAVAILABLE", "Не удалось подключиться к LLM endpoint")

    monkeypatch.setattr(llm, "list_models", boom)
    assert _put_llm(client).status_code == 200
    r = client.post("/api/settings/llm/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["code"] == "LLM_UNAVAILABLE"
    g = client.get("/api/settings/llm").json()
    assert g["last_test_ok"] is False and g["last_test_code"] == "LLM_UNAVAILABLE"


def test_ask_requires_configured_llm(client):
    _login_admin(client)
    did = _make_dataset(client)
    r = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                      "question": "Выручка по регионам"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "LLM_NOT_CONFIGURED"
    assert _put_llm(client).status_code == 200
    r = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                      "question": "Выручка по регионам"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "LLM_NOT_CONFIGURED"


def test_ask_sql_ok_on_dataset(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    calls = _mock_chat(monkeypatch, [_reply(
        sql=GOOD_SQL, assumptions=["Сумма по полю amount"],
        chart={"type": "bar", "x": "region", "y": "total"})])
    r = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                      "question": "Какая сумма по регионам?"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["columns"] == ["region", "total"]
    assert body["rows"] == [["Казань", 50.0], ["Москва", 300.0]]
    assert body["row_count"] == 2 and body["truncated"] is False
    assert "300" in body["answer"] and "Казань" in body["answer"]
    assert "_pbi_q" in body["sql_final"]
    assert body["chart"] == {"type": "bar", "x": "region", "y": "total"}
    assert body["llm"]["attempts"] == 1 and body["llm"]["model"] == "test-model"
    prompt = json.dumps(calls[0], ensure_ascii=False)
    assert SLUG in prompt and "amount" in prompt and "Какая сумма по регионам?" in prompt


def test_ask_clarify(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    _mock_chat(monkeypatch, [_reply(
        decision="clarify",
        clarifying_question="Считать частоту по числу покупок или заказов?")])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                         "question": "Самые частопокупаемые товары"}).json()
    assert body["status"] == "clarify"
    assert "частоту" in body["clarifying_question"]
    assert body["rows"] is None and body["sql_final"] is None


def test_ask_refuse(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    _mock_chat(monkeypatch, [_reply(decision="refuse", refusal_reason="В данных нет истории цен")])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                         "question": "Динамика цен за март"}).json()
    assert body["status"] == "refused" and "истории цен" in body["refusal_reason"]


def test_ask_retry_after_invalid_sql_then_ok(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    calls = _mock_chat(monkeypatch, [
        _reply(sql="SELECT * FROM secret_table"),
        _reply(sql=GOOD_SQL),
    ])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                         "question": "Сумма по регионам"}).json()
    assert body["status"] == "ok", body
    assert body["llm"]["attempts"] == 2 and len(calls) == 2
    assert any("отклонён валидатором" in m["content"] for m in calls[1] if m["role"] == "user")
    assert body["rows"] == [["Казань", 50.0], ["Москва", 300.0]]


def test_ask_retry_exhausted(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    calls = _mock_chat(monkeypatch, [_reply(sql="SELECT * FROM secret_table"),
                                     _reply(sql="SELECT * FROM secret_table")])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                         "question": "Сумма по регионам"}).json()
    assert body["status"] == "error"
    assert body["error"]["code"] == "SQL_TABLE_NOT_ALLOWED"
    assert body["rows"] is None and body["sql_candidate"] == "SELECT * FROM secret_table"
    assert body["llm"]["attempts"] == 2 and len(calls) == 2


def test_ask_rules_resolved_and_invalid_chart_dropped(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    kb = client.post("/api/kb", json={"kind": "metric", "key": "revenue_sum", "title": "Сумма выручки",
                                      "status": "active",
                                      "data": {"description": "Сумма amount",
                                               "formula": f"SUM({SLUG}.amount)"}})
    assert kb.status_code == 201, kb.text
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL, used_rules=["metric:revenue_sum", "metric:missing"],
                                    chart={"type": "bar", "x": "region", "y": "не_такой_столбец"})])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                         "question": "Сумма выручки по регионам"}).json()
    assert body["status"] == "ok"
    assert body["rules"] == [{"kind": "metric", "key": "revenue_sum",
                              "title": "Сумма выручки", "version": 1}]
    assert body["chart"] is None


def test_ask_llm_unavailable(client, llm_ready, monkeypatch, db_session):
    did = _make_dataset(client)
    _mock_chat(monkeypatch, [llm.LlmError("LLM_UNAVAILABLE", "LLM endpoint недоступен")])
    r = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                      "question": "Сумма по регионам"})
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "LLM_UNAVAILABLE"
    events = db_session.query(AuditEvent).filter(AuditEvent.event_type == "llm.ask").all()
    assert any(e.outcome == "failure" and e.error_code == "LLM_UNAVAILABLE" for e in events)


def test_ask_bad_format_limited_retries(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    calls = _mock_chat(monkeypatch, ["это не JSON", "и это тоже не JSON"])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                         "question": "Сумма по регионам"}).json()
    assert body["status"] == "error"
    assert body["error"]["code"] == "LLM_BAD_FORMAT"
    assert body["llm"]["attempts"] == 2 and len(calls) == 2


def test_ask_business_user_can_ask(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                    "password": "Biz1nessPass!", "roles": ["business"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"email": "biz@example.com",
                                                 "password": "Biz1nessPass!"}).status_code == 200
    _mock_chat(monkeypatch, [_reply(sql=GOOD_SQL)])
    r = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                      "question": "Сумма по регионам"})
    assert r.status_code == 200 and r.json()["status"] == "ok", r.text


def test_ask_retry_after_exec_column_error(client, llm_ready, monkeypatch):
    did = _make_dataset(client)
    calls = _mock_chat(monkeypatch, [
        _reply(sql=f"SELECT no_such_column FROM {SLUG}"),
        _reply(sql=GOOD_SQL),
    ])
    body = client.post("/api/ask", json={"target_type": "dataset", "target_id": did,
                                          "question": "Сумма по регионам"}).json()
    assert body["status"] == "ok", body
    assert body["llm"]["attempts"] == 2 and len(calls) == 2
    assert any("не выполнился" in m["content"] for m in calls[1] if m["role"] == "user")
