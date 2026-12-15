import io
from pathlib import Path

from openpyxl import Workbook

from app.core.config import get_settings
from app.services.settings import set_setting

ADMIN = {"email": "admin@example.com", "password": "Adm1nPassw0rd!", "full_name": "Администратор"}

CSV_BASIC = (
    "date;region;amount;qty\n"
    "2025-01-15;Москва;12500.50;3\n"
    "2025-02-03;Казань;8000;1\n"
    "2025-02-20;Москва;4500.25;2\n"
).encode("utf-8")

CSV_BAD = (
    "id;client;amount\n"
    "1;ООО Ромашка;100\n"
    "2;ИП Иванов;abc\n"
    "3;ЗАО Заря;300\n"
).encode("utf-8")


def _login_admin(client):
    assert client.post("/api/setup/init", json=ADMIN).status_code == 201
    r = client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.status_code == 200, r.text


def _upload(client, filename, content):
    return client.post("/api/imports/upload",
                       files={"file": (filename, content, "application/octet-stream")})


def _make_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Товары"
    ws.append(["Код", "Название", "Цена"])
    ws.append([1, "Ноутбук", 65000])
    ws.append([2, "Мышь", 1500])
    ws2 = wb.create_sheet("Продажи")
    ws2.append(["Дата", "Сумма", "Сумма со скидкой"])
    ws2.append(["2025-01-01", 1000, "=B2*0.9"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_csv_preview_and_import(client):
    _login_admin(client)
    r = _upload(client, "sales.csv", CSV_BASIC)
    assert r.status_code == 201, r.text
    up = r.json()
    assert up["format"] == "csv" and up["delimiter"] == ";"
    upload_id = up["upload_id"]

    prev = client.get(f"/api/imports/{upload_id}/preview").json()
    cols = {c["source_name"]: c for c in prev["columns"]}
    assert cols["date"]["inferred_type"] == "date"
    assert cols["amount"]["inferred_type"] == "number"
    assert cols["qty"]["inferred_type"] == "integer"
    assert cols["region"]["inferred_type"] == "text"
    assert prev["rows"][0][1] == "Москва"
    assert prev["total_rows"] == 3

    r = client.post(f"/api/imports/{upload_id}/import", json={"datasets": [{"name": "Продажи"}]})
    assert r.status_code == 200, r.text
    item = r.json()["results"][0]
    assert item["status"] == "ready", item
    assert item["rows_loaded"] == 3 and item["rows_rejected"] == 0
    assert item["column_count"] == 4
    dataset_id = item["dataset_id"]

    rows = client.get("/api/datasets").json()
    ds = next(d for d in rows if d["id"] == dataset_id)
    assert ds["name"] == "Продажи" and ds["row_count"] == 3 and ds["column_count"] == 4
    assert ds["status"] == "ready"
    assert {c["name"] for c in ds["columns"]} == {"date", "region", "amount", "qty"}
    assert ds["has_error_report"] is False

    sample = client.get(f"/api/datasets/{dataset_id}/sample", params={"limit": 5}).json()
    assert sample["columns"] == ["date", "region", "amount", "qty"]
    assert sample["rows"][0][0] == "2025-01-15"
    assert sample["rows"][0][2] == 12500.5


def test_csv_custom_types_and_error_report(client):
    _login_admin(client)
    upload_id = _upload(client, "bad.csv", CSV_BAD).json()["upload_id"]

    prev = client.get(f"/api/imports/{upload_id}/preview").json()
    cols = {c["source_name"]: c for c in prev["columns"]}
    assert cols["amount"]["inferred_type"] == "text"  # из-за значения «abc»

    payload = {"datasets": [{
        "name": "Продажи с ошибками",
        "columns": [
            {"source": "id", "type": "integer"},
            {"source": "client", "type": "text"},
            {"source": "amount", "type": "number"},
        ],
    }]}
    r = client.post(f"/api/imports/{upload_id}/import", json=payload)
    assert r.status_code == 200, r.text
    item = r.json()["results"][0]
    assert item["status"] == "ready"
    assert item["rows_loaded"] == 2 and item["rows_rejected"] == 1
    dataset_id = item["dataset_id"]

    ds = client.get(f"/api/datasets/{dataset_id}").json()
    assert ds["has_error_report"] is True and ds["rejected_rows"] == 1

    report = client.get(f"/api/datasets/{dataset_id}/error-report")
    assert report.status_code == 200
    text = report.content.decode("utf-8-sig")
    assert "row_number,column,value,reason" in text
    assert "amount" in text and "abc" in text
    assert "не число" in text


def test_xlsx_multiple_sheets_and_formulas(client):
    _login_admin(client)
    r = _upload(client, "multi.xlsx", _make_xlsx())
    assert r.status_code == 201, r.text
    up = r.json()
    assert up["format"] == "xlsx"
    assert [s["name"] for s in up["sheets"]] == ["Товары", "Продажи"]
    upload_id = up["upload_id"]

    prev = client.get(f"/api/imports/{upload_id}/preview", params={"sheet": "Продажи"}).json()
    assert prev["sheet"] == "Продажи"
    assert any("формул" in w for w in prev["warnings"])
    assert prev["rows"][0][2] == ""  # формула без сохранённого значения → пусто, не исполняется

    payload = {"datasets": [
        {"sheet": "Товары", "name": "Товары XLSX"},
        {"sheet": "Продажи", "name": "Продажи XLSX"},
    ]}
    r = client.post(f"/api/imports/{upload_id}/import", json=payload)
    assert r.status_code == 200, r.text
    results = {it["name"]: it for it in r.json()["results"]}
    assert results["Товары XLSX"]["status"] == "ready"
    assert results["Товары XLSX"]["rows_loaded"] == 2
    assert results["Продажи XLSX"]["status"] == "ready"
    assert results["Продажи XLSX"]["rows_loaded"] == 1

    prod = client.get(f"/api/datasets/{results['Продажи XLSX']['dataset_id']}").json()
    assert {c["name"] for c in prod["columns"]} == {"data", "summa", "summa_so_skidkoy"}
    sample = client.get(f"/api/datasets/{prod['id']}/sample").json()
    assert sample["rows"][0][2] is None

    goods = client.get(f"/api/datasets/{results['Товары XLSX']['dataset_id']}").json()
    assert {c["name"] for c in goods["columns"]} == {"kod", "nazvanie", "cena"}


def test_import_limits_and_name_conflicts(client, db_session):
    _login_admin(client)

    # формат
    r = _upload(client, "data.txt", b"hello")
    assert r.status_code == 422 and r.json()["error"]["code"] == "UNSUPPORTED_FORMAT"

    # лимит столбцов проверяется уже при загрузке
    set_setting(db_session, "import_max_columns", 2)
    r = _upload(client, "sales.csv", CSV_BASIC)
    assert r.status_code == 422 and r.json()["error"]["code"] == "COLUMN_LIMIT_EXCEEDED"
    set_setting(db_session, "import_max_columns", 100)

    # суммарный лимит хранилища
    set_setting(db_session, "import_max_total_mb", 0)
    r = _upload(client, "sales.csv", CSV_BASIC)
    assert r.status_code == 413 and r.json()["error"]["code"] == "STORAGE_LIMIT_EXCEEDED"
    set_setting(db_session, "import_max_total_mb", 1024)

    # лимит строк проверяется при импорте — набор не публикуется
    set_setting(db_session, "import_max_rows", 2)
    upload_id = _upload(client, "sales.csv", CSV_BASIC).json()["upload_id"]
    r = client.post(f"/api/imports/{upload_id}/import", json={"datasets": [{"name": "Слишком много строк"}]})
    item = r.json()["results"][0]
    assert item["status"] == "error" and item["error_code"] == "ROW_LIMIT_EXCEEDED"
    assert client.get("/api/datasets").json() == []
    set_setting(db_session, "import_max_rows", 200000)

    # конфликт имён
    r = client.post(f"/api/imports/{upload_id}/import", json={"datasets": [{"name": "Продажи"}]})
    assert r.json()["results"][0]["status"] == "ready"
    r = client.post(f"/api/imports/{upload_id}/import", json={"datasets": [{"name": "Продажи"}]})
    item = r.json()["results"][0]
    assert item["status"] == "error" and item["error_code"] == "DATASET_NAME_TAKEN"


def test_delete_dataset_removes_files_and_business_rights(client):
    _login_admin(client)
    upload_id = _upload(client, "sales.csv", CSV_BASIC).json()["upload_id"]
    item = client.post(f"/api/imports/{upload_id}/import",
                       json={"datasets": [{"name": "Продажи"}]}).json()["results"][0]
    dataset_id = item["dataset_id"]
    ds_dir = Path(get_settings().data_dir) / "imports" / dataset_id
    assert ds_dir.exists()

    client.post("/api/users", json={"email": "biz@example.com", "full_name": "Бизнес",
                                    "password": "Biz1nessPass!", "roles": ["business"]})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={
        "email": "biz@example.com", "password": "Biz1nessPass!"}).status_code == 200

    assert [d["name"] for d in client.get("/api/datasets").json()] == ["Продажи"]
    assert client.get(f"/api/datasets/{dataset_id}/sample").status_code == 200
    assert _upload(client, "sales.csv", CSV_BASIC).status_code == 403
    assert client.delete(f"/api/datasets/{dataset_id}").status_code == 403

    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={
        "email": ADMIN["email"], "password": ADMIN["password"]}).status_code == 200
    assert client.delete(f"/api/datasets/{dataset_id}").status_code == 200
    assert not ds_dir.exists()
    assert client.get("/api/datasets").json() == []
    assert client.get(f"/api/datasets/{dataset_id}").status_code == 404
