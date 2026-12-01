"""Тестови. Интеграциските тестови бараат вистински PostgreSQL:

    TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/ilios_test pytest

ВНИМАНИЕ: шемата „public“ во тест-базата се брише пред секој тест.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DB = os.environ.get("TEST_DATABASE_URL")
ADMIN_EMAIL = "admin@ilios.mk"
ADMIN_INITIAL = "Pocetna-Lozinka-2026"
ADMIN_PASSWORD = "Nova-Lozinka-ILIOS-7"


@pytest.fixture
def db_url():
    if not TEST_DB:
        pytest.skip("TEST_DATABASE_URL не е поставен (потребен е PostgreSQL)")
    import psycopg

    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    return TEST_DB


@pytest.fixture
def fake_google():
    from tests.fakes import build_ilios_drive

    return build_ilios_drive()


@pytest.fixture
def app(db_url, fake_google, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("APP_ENV", "test")
    from app import create_app
    from app.bootstrap import bootstrap

    google, _ids = fake_google
    application = create_app({
        "TESTING": True,
        "DISCOVERY_SYNC": True,
        "GOOGLE_CLIENT_FACTORY": lambda: google,
        "ADMIN_EMAIL": ADMIN_EMAIL,
        "ADMIN_INITIAL_PASSWORD": ADMIN_INITIAL,
        "ADMIN_FULL_NAME": "Ана Администратор",
        "COOKIE_SECURE": "false",
    })
    bootstrap(application.config)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


_CSRF = re.compile(r'name="csrf_token" value="([^"]+)"|name="csrf-token" content="([^"]+)"')


def csrf_of(html: str) -> str:
    m = _CSRF.search(html)
    assert m, "нема CSRF токен на страницата"
    return m.group(1) or m.group(2)


def login(client, email, password):
    page = client.get("/login").get_data(as_text=True)
    return client.post("/login", data={"email": email, "password": password, "csrf_token": csrf_of(page)})


def post(client, url, data=None, page="/", **kw):
    token = csrf_of(client.get(page).get_data(as_text=True))
    payload = dict(data or {})
    payload["csrf_token"] = token
    return client.post(url, data=payload, **kw)


@pytest.fixture
def admin_client(client):
    r = login(client, ADMIN_EMAIL, ADMIN_INITIAL)
    assert r.status_code == 302 and r.headers["Location"].endswith("/password")
    r = post(client, "/password", {"current_password": ADMIN_INITIAL, "new_password": ADMIN_PASSWORD,
                                   "new_password_repeat": ADMIN_PASSWORD}, page="/password")
    assert r.status_code == 302, r.get_data(as_text=True)
    return client


def set_root(client, root_id, mapping_id=""):
    return post(client, "/admin/settings", {
        "root_folder": f"https://drive.google.com/drive/folders/{root_id}?usp=sharing",
        "master_mapping": mapping_id,
        "sheet_title": "", "header_row": "", "code_regex": "",
        "max_items": "20000", "max_depth": "30", "register_profile_limit": "100", "max_excel_mb": "15",
    }, page="/admin/settings")
