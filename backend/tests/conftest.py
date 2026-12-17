import os

os.environ.setdefault("PBI_SECRET_KEY", "test-secret-key-0123456789abcdef0123456789abcdef")
os.environ["PBI_DATA_DIR"] = "/tmp/pbi_test_data"

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings, get_test_database_url
from app.db.base import Base
from app.db.session import get_db
import app.models  # noqa: F401  — регистрирует модели; ВАЖНО: до импорта app.main
from app.main import app  # noqa: E402  — после app.models, иначе имя app перезапишет модуль


@pytest.fixture(scope="session")
def engine():
    s = get_settings()
    test_db = f"{s.db_name}_test"
    with psycopg.connect(
        host=s.db_host, port=s.db_port, user=s.db_user, password=s.db_password,
        dbname=s.db_name, autocommit=True,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (test_db,))
            if cur.fetchone() is None:
                cur.execute(f'CREATE DATABASE "{test_db}"')

    eng = create_engine(get_test_database_url())
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def db_session(engine):
    TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = TestSession()
    yield session
    session.close()


@pytest.fixture()
def client(engine, db_session):
    db_session.execute(text("TRUNCATE users, audit_events, app_settings, datasources, source_objects, datasets, dataset_uploads, kb_entries, kb_entry_revisions, chats, chat_messages RESTART IDENTITY CASCADE"))
    db_session.commit()

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
