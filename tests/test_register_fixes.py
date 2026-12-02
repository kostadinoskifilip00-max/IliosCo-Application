"""Регресиски тестови за наодите од независниот преглед на ФАЗА 3 (поправени)."""
from __future__ import annotations

import io
import shutil

import psycopg
import pytest
from openpyxl import load_workbook

from app import db
from app import registers as R
from app.google import GoogleApiError
from tests import test_registers
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, login, post
from tests.fakes import GSHEET, XLSX, xlsx_bytes
from tests.test_documents import _as_user
from tests.test_registers import CHECK, _register, _source, _sql, _sync

checklist = test_registers.checklist  # ист fixture како во test_registers


def _close(app, standard="ifs", year=2025):
    with app.test_request_context():
        try:
            return R.close_period(standard, year, None, db.fetch_one("SELECT * FROM users ORDER BY id LIMIT 1"))
        finally:
            db.close_conn()


def _page(client, r):
    return client.get(r.headers["Location"]).get_data(as_text=True)


def test_carried_open_item_stays_after_it_is_closed_in_drive(admin_client, app, checklist):
    google, ids = checklist
    x = _register(admin_client, "Хигиена", closed_column="Затворено")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    _close(app)
    changed = [list(r) for r in CHECK]
    changed[3][3] = "15.01.2026"                       # пренесената ставка се затвора во Drive во 2026
    google.blobs[ids["f05"]] = xlsx_bytes(changed, title="Чек-листа")
    _sync(admin_client)
    rows = _sql(app, "SELECT cells::text AS c FROM register_records WHERE register_id = %s", x)
    assert any("Ладилник" in r["c"] for r in rows)
    assert "Ладилник" in admin_client.get(f"/registers/{x}").get_data(as_text=True)


def test_closed_notice_does_not_reopen_without_new_change(admin_client, app, checklist):
    google, ids = checklist
    x = _register(admin_client, "Хигиена")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    _close(app)
    changed = [list(r) for r in CHECK]
    changed[2][2] = "Препишано подоцна"
    google.blobs[ids["f05"]] = xlsx_bytes(changed, title="Чек-листа")
    _sync(admin_client)
    nid = _sql(app, "SELECT id FROM register_notices WHERE status='open'")[0]["id"]
    post(admin_client, f"/registers/notices/{nid}/close", {"comment": "Проверено, во ред."}, page=f"/registers/{x}")
    _sync(admin_client)
    _sync(admin_client)
    assert _sql(app, "SELECT count(*) AS n FROM register_notices WHERE status='open'")[0]["n"] == 0
    changed[2][2] = "Уште една промена"                # нова промена: ново известување
    google.blobs[ids["f05"]] = xlsx_bytes(changed, title="Чек-листа")
    _sync(admin_client)
    assert _sql(app, "SELECT count(*) AS n FROM register_notices WHERE status='open'")[0]["n"] == 1


def test_register_added_after_closing_keeps_closed_period_rows(admin_client, app, checklist):
    google, ids = checklist
    a = _register(admin_client, "А")
    _source(admin_client, a, ids["f05"], "Чек-листа")
    _sync(admin_client)
    _close(app)
    copy = google.add("Друг регистар.xlsx", XLSX, ids["root"])
    google.blobs[copy] = xlsx_bytes(CHECK, title="Лист")
    b = _register(admin_client, "Б (додаден по затворањето)")
    _source(admin_client, b, copy, "Лист")
    _sync(admin_client)
    rows = _sql(app, "SELECT occurred_on FROM register_records WHERE register_id = %s", b)
    assert sum(bool(r["occurred_on"] and r["occurred_on"].year == 2025) for r in rows) == 2
    assert "надвор од архивата" in admin_client.get(f"/registers/{b}").get_data(as_text=True)


def test_sync_during_closing_cannot_unlock_the_period(admin_client, app, checklist, monkeypatch):
    google, ids = checklist
    x = _register(admin_client, "Хигиена")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    orig, raced = R.to_xlsx, []

    def racing(reg, rows):
        with app.app_context():                         # друг процес (cron) на своја врска
            raced.append(R.sync(None, google))
            db.close_conn()
        return orig(reg, rows)
    monkeypatch.setattr(R, "to_xlsx", racing)
    _close(app)
    monkeypatch.setattr(R, "to_xlsx", orig)
    assert raced and raced[0]["errors"] == 1            # синхронизацијата чека/одбива, не ги менува редовите
    assert _sql(app, "SELECT count(*) AS n FROM register_records WHERE period_id IS NOT NULL")[0]["n"] == 2
    _sync(admin_client)
    assert _sql(app, "SELECT count(*) AS n FROM register_notices")[0]["n"] == 0


def test_web_sync_reports_left_and_failures_do_not_starve(admin_client, app, checklist):
    google, ids = checklist
    x = _register(admin_client, "Многу извори")
    for i in range(13):
        f = google.add(f"Копија {i}.xlsx", XLSX, ids["root"])
        if i >= 10:
            google.blobs[f] = xlsx_bytes(CHECK, title="Чек-листа")
        _source(admin_client, x, f, "Чек-листа")
    assert "Уште 3 извори" in _page(admin_client, _sync(admin_client))
    _sync(admin_client)
    assert _sql(app, "SELECT count(*) AS n FROM register_records")[0]["n"] > 0


def test_all_tabs_source_reports_skipped_tab(admin_client, app, fake_google):
    google, ids = fake_google
    f = google.add("По месеци", GSHEET, ids["root"])
    google.sheets[f] = {"tabs": [
        {"title": "Јануари", "rows": [["Датум", "Опис"], ["05.01.2026", "а"], ["06.01.2026", "б"]]},
        {"title": "Февруари", "rows": [["Datum", "Опис"], ["05.02.2026", "в"], ["06.02.2026", "г"]]}]}
    x = _register(admin_client, "По месеци")
    _source(admin_client, x, f)
    page = _page(admin_client, _sync(admin_client))
    s = _sql(app, "SELECT last_error FROM register_sources")[0]
    assert s["last_error"] and "Февруари" in s["last_error"] and "Со грешка" in page


def test_rows_beyond_limit_are_reported_and_block_closing(admin_client, app, checklist):
    google, ids = checklist
    big = [["Датум", "Опис"]] + [["03.02.2025", f"ред {i}"] for i in range(R.MAX_ROWS + 200)]
    google.blobs[ids["f05"]] = xlsx_bytes(big, title="Чек-листа")
    x = _register(admin_client, "Голем")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    page = _page(admin_client, _sync(admin_client))
    assert str(R.MAX_ROWS) in (_sql(app, "SELECT last_error FROM register_sources")[0]["last_error"] or "")
    assert "Со грешка" in page
    with pytest.raises(R.Err):
        _close(app)


def test_restricted_register_does_not_leak(admin_client, app, checklist):
    _google, ids = checklist
    x = _register(admin_client, "Здравствени книшки", restricted="on")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    _close(app)
    _as_user(admin_client, "oddel@ilios.mk", "department_responsible")
    r = post(admin_client, "/registers/new", {"name": "Мој", "standard": "ifs", "mode": "sync"}, page="/registers/new")
    mine = int(r.headers["Location"].rsplit("/", 1)[-1])
    assert "Здравствени книшки" not in _page(admin_client, _source(admin_client, mine, ids["f05"], "Чек-листа"))
    assert post(admin_client, "/registers/sync", {"register": x}, page="/registers/").status_code == 403
    post(admin_client, "/logout")
    login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _as_user(admin_client, "revizor@ilios.mk", "auditor")
    assert "Здравствени книшки" not in admin_client.get(
        "/registers/archive/prepare?standard=ifs&year=2026").get_data(as_text=True)
    assert "Здравствени книшки" not in admin_client.get("/admin/audit").get_data(as_text=True)


def test_export_keeps_text_and_all_duplicate_columns(admin_client, app, checklist):
    rows = [{"file_name": "f", "sheet_title": "t", "row_number": 2, "occurred_on": None,
             "cells": [["Опис", "=2+2"], ["Белешка", "+ok"]]}]
    ws = load_workbook(io.BytesIO(R.to_xlsx({"name": "x"}, rows))).active
    assert ws.cell(2, 6).value == "=2+2" and ws.cell(2, 6).data_type == "s"
    google, ids = checklist
    google.blobs[ids["f05"]] = xlsx_bytes([["Датум", "Проба", "Проба", "Проба (2)"],
                                           ["03.02.2025", "прва", "втора", "трета"]], title="Чек-листа")
    x = _register(admin_client, "Дупли колони")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    out = [c.value for c in load_workbook(io.BytesIO(admin_client.get(f"/registers/{x}/export.xlsx").data)).active[2]]
    assert {"прва", "втора", "трета"} <= set(out)


def test_two_digit_year_and_day_first_assumption():
    assert R.parse_date("01.02.99").isoformat() == "1999-02-01"
    assert R.parse_date("01.02.26").isoformat() == "2026-02-01"
    assert R.parse_date("12/1/2026").isoformat() == "2026-01-12"   # дд/мм: македонски формат (претпоставка)


def test_ragged_and_sparse_rows_are_kept_or_counted(admin_client, app, fake_google, checklist):
    google, ids = fake_google
    f = google.add("Рагав", GSHEET, ids["root"])
    google.sheets[f] = {"tabs": [{"title": "Т", "rows": [["Датум", "Опис"], ["05.01.2026", "а", "забелешка"]]}]}
    x = _register(admin_client, "Рагав")
    _source(admin_client, x, f, "Т")
    _sync(admin_client)
    assert len(_sql(app, "SELECT cells FROM register_records")[0]["cells"]) == 3
    google.blobs[ids["f05"]] = xlsx_bytes([["Датум", "Опис"], ["03.02.2025", "а"], ["04.02.2025"], ["05.02.2025"]],
                                          title="Чек-листа")
    y = _register(admin_client, "Ретки")
    _source(admin_client, y, ids["f05"], "Чек-листа")
    _sync(admin_client)
    assert _sql(app, "SELECT last_sparse FROM register_sources WHERE register_id = %s", y)[0]["last_sparse"] == 2
    assert "2 реда со една ќелија" in admin_client.get(f"/registers/{y}").get_data(as_text=True)


def test_bad_params_and_double_approve_are_messages(admin_client, app, checklist, monkeypatch):
    _g, ids = checklist
    x = _register(admin_client, "Хигиена")
    app.config["PROPAGATE_EXCEPTIONS"] = False
    for u in (f"/registers/{x}?year=%C2%B2", "/registers/archive/prepare?standard=ifs&year=9999",
              "/registers/archive/prepare?standard=ifs&year=-5"):
        assert admin_client.get(u).status_code in (200, 302), u
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    with app.test_request_context():
        stale = R.closing_report("ifs", 2025)
        db.close_conn()
    _close(app)
    monkeypatch.setattr(R, "closing_report", lambda *a: stale)
    with pytest.raises(R.Err):
        _close(app)


def test_truncate_is_refused(admin_client, app, checklist):
    with psycopg.connect(app.config["DATABASE_URL"], autocommit=True) as c:
        for t in ("register_records", "register_period_files", "register_notices", "periods"):
            with pytest.raises(psycopg.errors.RaiseException):
                c.execute(f"TRUNCATE {t} CASCADE")


def test_standard_change_with_locked_rows_is_refused(admin_client, app, checklist):
    _g, ids = checklist
    x = _register(admin_client, "Хигиена")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    _sync(admin_client)
    _close(app)
    post(admin_client, f"/registers/{x}/edit", {"name": "Хигиена", "standard": "globalgap", "mode": "sync",
                                                "date_column": "Датум"}, page=f"/registers/{x}/edit")
    assert _sql(app, "SELECT standard FROM registers WHERE id = %s", x)[0]["standard"] == "ifs"


def test_closing_refused_while_a_source_failed(admin_client, app, checklist):
    google, ids = checklist
    x = _register(admin_client, "Хигиена")
    _source(admin_client, x, ids["f05"], "Чек-листа")
    google.errors[ids["f05"]] = GoogleApiError(403, "no access", "forbidden")
    _sync(admin_client)
    with pytest.raises(R.Err):
        _close(app)
    del google.errors[ids["f05"]]
    _sync(admin_client)
    assert _close(app)


def test_migration_0007_audits_the_quality_manager_revocation(db_url, tmp_path, monkeypatch):
    from app import catalog
    old = tmp_path / "mig"
    old.mkdir()
    for p in sorted(db.MIGRATIONS_DIR.glob("000[1-5]_*.sql")):
        shutil.copy(p, old / p.name)
    real = db.MIGRATIONS_DIR
    monkeypatch.setattr(db, "MIGRATIONS_DIR", old)
    db.migrate(db_url)
    with db.connect(db_url) as c:
        catalog.sync_catalog(c)
    monkeypatch.setattr(db, "MIGRATIONS_DIR", real)
    db.migrate(db_url)
    with db.connect(db_url) as c:
        n = c.execute("SELECT count(*) AS n FROM audit_log WHERE action = 'role.permissions_changed' AND entity_id = 'quality_manager' AND actor_label = 'систем (миграција 0006)'").fetchone()["n"]
    assert n == 1
