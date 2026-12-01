"""ФАЗА 3: регистри (синхронизација само со читање, годишни филтри) и годишно затворање."""
from __future__ import annotations

import io

import psycopg
import pytest
from openpyxl import load_workbook

from app import db
from app import registers as R
from tests.conftest import post
from tests.fakes import XLSX, xlsx_bytes
from tests.test_documents import _as_user

CHECK = [["Чек-листа за хигиена"], ["Датум", "Простор", "Состојба", "Затворено"],
         ["03.02.2025", "Магацин", "Во ред", "05.02.2025"],
         ["20.11.2025", "Ладилник", "Отворено", ""],
         ["10.01.2026", "Пакување", "Во ред", "11.01.2026"],
         ["", "Ходник", "Без датум", ""],
         ["7"]]  # само реден број: не е запис


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def _register(client, name, date="Датум", standard="ifs", **extra):
    data = {"name": name, "standard": standard, "mode": "sync", "date_column": date, **extra}
    r = post(client, "/registers/new", data, page="/registers/new")
    assert r.status_code == 302, r.get_data(as_text=True)
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def _source(client, reg_id, file_id, tab=""):
    return post(client, f"/registers/{reg_id}/sources", {"drive": file_id, "sheet_title": tab},
                page=f"/registers/{reg_id}")


def _sync(client):
    return post(client, "/registers/sync", page="/registers/")


@pytest.fixture
def checklist(fake_google):
    google, ids = fake_google
    google.blobs[ids["f05"]] = xlsx_bytes(CHECK, title="Чек-листа")
    return google, ids


def test_sync_sheet_and_xlsx_year_filter_and_no_date(admin_client, app, checklist):
    _google, ids = checklist
    x = _register(admin_client, "Хигиена", closed_column="Затворено")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    s = _register(admin_client, "Прием", date="Датум на прием")
    _source(admin_client, s, ids["evid"])  # Google Sheet, сите табови
    assert _sync(admin_client).status_code == 302
    rows = _sql(app, "SELECT register_id, occurred_on FROM register_records ORDER BY id")
    assert sum(r["register_id"] == x for r in rows) == 4 and sum(r["register_id"] == s for r in rows) == 2
    page = admin_client.get(f"/registers/{x}?year=2025").get_data(as_text=True)
    assert "Магацин" in page and "Ладилник" in page and "Пакување" not in page and "Ходник" not in page
    # Отворената ставка од 2025 останува видлива и во 2026 (точка 30.10).
    page = admin_client.get(f"/registers/{x}?year=2026").get_data(as_text=True)
    assert "Пакување" in page and "Ладилник" in page and "пренесено" in page and "Магацин" not in page
    page = admin_client.get(f"/registers/{x}?tab=nodate").get_data(as_text=True)
    assert "Ходник" in page and "Магацин" not in page
    r = admin_client.get(f"/registers/{x}/export.xlsx?year=2025")
    ws = load_workbook(io.BytesIO(r.data)).active
    assert r.status_code == 200 and ws.max_row == 3 and ws.cell(2, 4).value == "03.02.2025"


def test_one_tab_is_source_of_one_register_and_multi_source(admin_client, app, checklist):
    google, ids = checklist
    a = _register(admin_client, "А")
    _source(admin_client, a, ids["f05"], "Чек-листа")
    b = _register(admin_client, "Б")
    r = _source(admin_client, b, ids["f05"], "Чек-листа")
    assert "Паралелни регистри не се дозволени" in admin_client.get(r.headers["Location"]).get_data(as_text=True)
    _source(admin_client, b, ids["f05"])  # „сите табови“ на истата датотека: исто конфликт
    copy = google.add("Чек-листа копија.xlsx", XLSX, ids["root"])
    google.blobs[copy] = xlsx_bytes(CHECK, title="Чек-листа")
    _source(admin_client, a, copy, "Чек-листа")  # втора жива копија на истиот регистар
    _sync(admin_client)
    assert _sql(app, "SELECT count(*) AS n FROM register_sources WHERE register_id = %s", b)[0]["n"] == 0
    got = _sql(app, "SELECT count(DISTINCT source_id) AS s, count(*) AS n FROM register_records "
                    "WHERE register_id = %s", a)[0]
    assert (got["s"], got["n"]) == (2, 8)


def test_closing_is_management_only_freezes_and_locks(admin_client, app, checklist):
    _google, ids = checklist
    x = _register(admin_client, "Хигиена", closed_column="Затворено")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    page = admin_client.get("/registers/archive/prepare?standard=ifs&year=2025").get_data(as_text=True)
    assert "Извештај за годишно затворање" in page
    _as_user(admin_client, "qm@ilios.mk", "quality_manager")
    r = post(admin_client, "/registers/archive/close", {"standard": "ifs", "year": "2025", "confirm": "yes"},
             page="/registers/archive")
    assert r.status_code == 403
    post(admin_client, "/logout")
    from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, login
    login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _as_user(admin_client, "uprava@ilios.mk", "management")
    r = post(admin_client, "/registers/archive/close", {"standard": "ifs", "year": "2025", "confirm": "yes"},
             page="/registers/archive")
    assert r.status_code == 302
    locked = _sql(app, "SELECT cells FROM register_records WHERE period_id IS NOT NULL")
    assert [dict(r["cells"])["Простор"] for r in locked] == ["Магацин"]  # отворениот „Ладилник“ не се архивира
    f = _sql(app, "SELECT f.row_count, s.size_bytes FROM register_period_files f "
                  "JOIN stored_files s ON s.sha256 = f.sha256")
    assert f[0]["row_count"] == 1 and f[0]["size_bytes"] > 0
    assert admin_client.get(f"/registers/archive/1/{x}.xlsx").status_code == 200
    with pytest.raises(psycopg.errors.RaiseException), psycopg.connect(app.config["DATABASE_URL"]) as c:
        c.execute("UPDATE register_records SET cells = '[]' WHERE period_id IS NOT NULL")
    with pytest.raises(psycopg.errors.RaiseException), psycopg.connect(app.config["DATABASE_URL"]) as c:
        c.execute("DELETE FROM periods")


def test_change_in_closed_period_becomes_notice(admin_client, app, checklist):
    google, ids = checklist
    x = _register(admin_client, "Хигиена")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    with app.test_request_context():
        R.close_period("ifs", 2025, None, _sql(app, "SELECT * FROM users LIMIT 1")[0])
        db.close_conn()
    changed = [list(r) for r in CHECK]
    changed[2][2] = "Препишано подоцна"
    google.blobs[ids["f05"]] = xlsx_bytes(changed, title="Чек-листа")
    _sync(admin_client)
    n = _sql(app, "SELECT detail FROM register_notices WHERE status = 'open'")
    assert len(n) == 1 and "1 нови или изменети и 1" in n[0]["detail"]
    frozen = [dict(r["cells"])["Состојба"] for r in _sql(app, "SELECT cells FROM register_records WHERE period_id IS NOT NULL")]
    assert "Во ред" in frozen and "Препишано подоцна" not in frozen
    _sync(admin_client)  # истата состојба: истото известување, не ново
    assert len(_sql(app, "SELECT id FROM register_notices")) == 1


def test_restricted_register_hidden_without_permission(admin_client, app, checklist):
    x = _register(admin_client, "Здравствени книшки", restricted="on")
    _as_user(admin_client, "revizor@ilios.mk", "auditor")
    assert admin_client.get(f"/registers/{x}").status_code == 403
    assert "Здравствени книшки" not in admin_client.get("/registers/").get_data(as_text=True)


def test_gg_closing_refused_until_season_set_and_off_season(admin_client, app, fake_google):
    google, ids = fake_google
    google.sheets[ids["treat"]]["tabs"][0]["rows"].append(["П-2", "15.07.2025", "Средство Y", "1 l/ha", "МК"])
    g = _register(admin_client, "Третмани", standard="globalgap")
    _source(admin_client, g, ids["treat"])
    _sync(admin_client)
    r = admin_client.get("/registers/archive/prepare?standard=globalgap&year=2024", follow_redirects=True)
    assert "Сезоната за GlobalG.A.P. не е поставена" in r.get_data(as_text=True)
    with app.test_request_context():
        from app import settings_store
        settings_store.save({"periods.gg_start_month": 8, "periods.gg_season_end_month": 6}, None)
        rep = R.closing_report("globalgap", 2024)
        db.close_conn()
    assert rep["label"] == "2024/25" and rep["registers"][0]["rows"] == 1 and rep["registers"][0]["off_season"] == 1


def test_parse_date():
    assert R.parse_date("03.02.2025").isoformat() == "2025-02-03"
    assert R.parse_date("2025-02-03 10:00").isoformat() == "2025-02-03"
    assert R.parse_date("3/2/25").isoformat() == "2025-02-03"
    assert R.parse_date("31.02.2025") is None and R.parse_date("февруари") is None
