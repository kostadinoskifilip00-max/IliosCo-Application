"""Регресиски тестови за наодите од независниот преглед на ФАЗА 8 (поправени)."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import os
import resource
import zipfile

import openpyxl
import pytest
from flask import g

from app import db, settings_store
from app import kpi as K
from app import registers as R
from tests import test_kpi
from tests.conftest import post
from tests.test_kpi import _pack

data = test_kpi.data  # фикстурата од test_kpi


def _store(content: bytes, mime="application/pdf") -> str:
    sha = hashlib.sha256(content).hexdigest()
    db.execute("INSERT INTO stored_files (sha256, size_bytes, mime_type, content) VALUES (%s, %s, %s, %s) "
               "ON CONFLICT DO NOTHING", (sha, len(content), mime, content))
    return sha


def _doc(uid, title, label="01", status="active", eff=dt.date(2024, 1, 1), eff_to=None, content=None, doc=None,
         standard="ifs"):
    if doc is None:
        doc = db.fetch_val("INSERT INTO documents (title, standard) VALUES (%s, %s) RETURNING id", (title, standard))
    vid = db.fetch_val("""INSERT INTO document_versions (document_id, version_label, status, change_type, approved_on,
                              approved_by, effective_from, effective_to, review_due)
                          VALUES (%s, %s, %s, 'initial', %s, %s, %s, %s, %s) RETURNING id""",
                       (doc, label, status, eff, uid, eff, eff_to, dt.date(2099, 1, 1)))
    sha = _store(content) if content else None
    fid = db.fetch_val("""INSERT INTO document_files (document_version_id, drive_file_id, file_name, frozen_pdf_sha256,
                              frozen_at) VALUES (%s, %s, 'f.docx', %s, %s) RETURNING id""",
                       (vid, f"drv{vid:017d}", sha, dt.datetime.now(dt.UTC) if sha else None))
    return doc, vid, fid


def _index(z):
    wb = openpyxl.load_workbook(io.BytesIO(z.read("index.xlsx")))
    return [list(r) for r in wb.active.iter_rows(values_only=True)][1:]


def _kpis(app, standard="ifs", year=2025):
    with app.test_request_context():
        g.user = db.fetch_one("SELECT * FROM users WHERE email = 'admin@ilios.mk'")
        try:
            return K.compute(standard, year)["kpis"]
        finally:
            db.close_conn()


def test_unicode_digit_year_is_a_message_not_500(admin_client, data):
    admin_client.application.config["PROPAGATE_EXCEPTIONS"] = False
    assert admin_client.get("/kpi/?year=²⁰²⁵").status_code == 200
    assert admin_client.get("/kpi/export.xlsx?year=²⁰²⁵").status_code == 302
    assert post(admin_client, "/kpi/pack", {"standard": "ifs", "year": "²⁰²⁵"}, page="/kpi/pack").status_code == 302


def test_closed_period_pack_keeps_rows_outside_the_frozen_copy(admin_client, app, data):
    with app.test_request_context():
        g.user = db.fetch_one("SELECT * FROM users WHERE email = 'admin@ilios.mk'")
        db.execute("UPDATE register_sources SET last_synced_at = now(), last_error = NULL")
        R.close_period("ifs", 2025, "review", g.user)
        db.close_conn()
    z = _pack(admin_client)
    names = [n for n in z.namelist() if "NC регистар" in n]
    rows = sum(openpyxl.load_workbook(io.BytesIO(z.read(n))).active.max_row - 1 for n in names)
    assert len(names) == 2 and rows == 2            # замрзната копија + отворената неусогласеност од 02.05.2025
    health = [r for r in _index(z) if r[0] == "Регистри" and "Здравствени" in (r[1] or "")]
    assert health and "без замрзнати" in health[0][6] and "незатворен" not in health[0][6]


def test_gg_pack_findings_and_k14_use_the_season(admin_client, app, data):
    uid = data["uid"]
    with app.app_context():
        with db.tx():
            settings_store.save({"periods.gg_start_month": 8}, None)
            a_prev = db.fetch_val("INSERT INTO audits (year, planned_month, standard, area, auditor_id) VALUES "
                                  "(2025, 3, 'globalgap', 'Март 2025', %s) RETURNING id", (uid,))
            a_in = db.fetch_val("INSERT INTO audits (year, planned_month, standard, area, auditor_id) VALUES "
                                "(2026, 2, 'globalgap', 'Февруари 2026', %s) RETURNING id", (uid,))
            db.execute("INSERT INTO audit_findings (public_id, audit_id, description, classification) VALUES "
                       "('F-PREV', %s, 'претходна сезона', 'minor'), ('F-IN', %s, 'во сезоната', 'major')",
                       (a_prev, a_in))
        db.close_conn()
    r = post(admin_client, "/kpi/pack", {"standard": "globalgap", "year": "2025"}, page="/kpi/pack")
    html = zipfile.ZipFile(io.BytesIO(r.data)).read("index.html").decode()
    assert "F-IN" in html and "F-PREV" not in html
    assert _kpis(app, "globalgap", 2025)["K14"]["n"] == 1


def test_k3_k6_no_data_when_capa_register_never_synced(admin_client, app):
    with app.app_context():
        with db.tx():
            db.execute("INSERT INTO registers (name, standard, mode, date_column, closed_column, capa_view) VALUES "
                       "('I5 (несинхронизиран)', 'ifs', 'sync', 'Датум', 'Затворено', true)")
        db.close_conn()
    k = _kpis(app)
    assert k["K3"]["value"] is None and k["K6"]["value"] is None


def test_k2_counts_only_documents_in_force(admin_client, app, data):
    uid = data["uid"]
    with app.app_context():
        with db.tx():
            doc, vid, fid = _doc(uid, "Повлечен документ")
            run = db.fetch_val("INSERT INTO reconcile_runs (started_by) VALUES (%s) RETURNING id", (uid,))
            db.execute("INSERT INTO reconcile_notices (document_file_id, kind, detail, first_run_id, last_run_id) "
                       "VALUES (%s, 'content_changed', 'x', %s, %s)", (fid, run, run))
            db.execute("UPDATE document_versions SET status = 'withdrawn', effective_to = %s WHERE id = %s",
                       (dt.date(2025, 6, 1), vid))
            db.execute("UPDATE documents SET status = 'withdrawn', withdrawn_reason = 'x' WHERE id = %s", (doc,))
        db.close_conn()
    assert _kpis(app)["K2"]["value"] == 0


def test_pack_sections_use_status_at_period_end(admin_client, app, data):
    uid = data["uid"]
    with app.app_context():
        with db.tx():
            doc, _v, _f = _doc(uid, "План за чистење", "01", "superseded", dt.date(2024, 1, 1), dt.date(2026, 2, 28),
                               b"%PDF-1.4 v1")
            _doc(uid, "План за чистење", "02", "active", dt.date(2026, 3, 1), None, b"%PDF-1.4 v2", doc=doc)
        db.close_conn()
    rows = [r for r in _index(_pack(admin_client)) if "План за чистење" in (r[1] or "")]
    assert [r[0] for r in rows] == ["Документи во сила"]


def test_k7_counts_only_confirmed_analyses(admin_client, app, data):
    uid = data["uid"]
    with app.app_context():
        with db.tx():
            cid = db.fetch_val("""INSERT INTO lab_criteria (parameter, unit, max_value, source_note, created_by,
                                      approved_by, approved_at) VALUES ('Cd', 'mg/kg', 1, 'тест', %s, %s, now())
                                  RETURNING id""", (uid, uid))
            aid = db.fetch_val("INSERT INTO lab_analyses (category, sampled_on, laboratory) VALUES "
                               "('final_product', %s, 'Лаб') RETURNING id", (dt.date(2025, 3, 1),))
            db.execute("INSERT INTO lab_results (analysis_id, parameter, value_text, value_num, unit) VALUES "
                       "(%s, 'Cd', '5', 5, 'mg/kg')", (aid,))
            assert db.fetch_val("SELECT conformity FROM lab_results WHERE analysis_id = %s", (aid,)) \
                == "non_conforming" and cid
        db.close_conn()
    assert _kpis(app)["K7"]["value"] is None      # нацрт-резултатите не влегуваат во KPI


def test_process_filter_escapes_like_and_hrefs_are_encoded(admin_client, app, data):
    uid = data["uid"]
    with app.app_context():
        with db.tx():
            _doc(uid, "AxB процедура", content=b"%PDF-1.4 axb")
            _doc(uid, "A_B #1 процедура", content=b"%PDF-1.4 a_b")
            _doc(uid, "Без стандард", standard=None)
        db.close_conn()
    titles = [r[1] for r in _index(_pack(admin_client, process="A_B")) if r[0] == "Документи во сила"]
    assert any("A_B" in t for t in titles) and not any("AxB" in t for t in titles)
    z = _pack(admin_client)
    html = z.read("index.html").decode()
    assert "%23" in html and 'href="dokumenti/A_B #1' not in html
    assert any(r[0] == "Документи без стандард" and "Без стандард" in r[1] for r in _index(z))


@pytest.mark.skipif(not os.environ.get("REVIEW_BIG"), reason="set REVIEW_BIG=1")
def test_pack_memory_is_about_one_file(admin_client, app, data):
    n, size = int(os.environ.get("REVIEW_N", "20")), int(os.environ.get("REVIEW_MB", "10")) * 1024 * 1024
    with app.app_context():
        for i in range(n):
            with db.tx():
                _doc(data["uid"], f"Голем документ {i}", content=b"%PDF-1.4" + os.urandom(size - 8))
        db.close_conn()
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    page = admin_client.get("/kpi/pack")
    token = page.get_data(as_text=True).split('name="csrf_token" value="')[1].split('"')[0]
    r = admin_client.post("/kpi/pack", data={"standard": "ifs", "year": "2025", "csrf_token": token}, buffered=False)
    total = sum(len(c) for c in r.response)           # чита во делови, без да го чува целиот ZIP
    r.close()
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    mb = 1024 * 1024
    print(f"\n{n} x {size // mb} MB -> zip {total // mb} MB, peak RSS +{(after - before) // mb} MB")
    assert total > n * size * 0.9
