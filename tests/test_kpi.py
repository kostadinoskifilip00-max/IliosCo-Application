"""ФАЗА 8: KPI само од реални записи, цели и потврди (само додавање), Audit Pack со ограничени регистри."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import zipfile

import psycopg
import pytest
from flask import g

from app import db
from app import kpi as K
from tests.conftest import post
from tests.test_documents import _as_user

D25 = dt.date(2025, 3, 10)


def _uid(app):
    with app.app_context():
        return db.fetch_val("SELECT id FROM users WHERE email = 'admin@ilios.mk'")


def _register(name: str, restricted: bool, rows: list[tuple]) -> int:
    rid = db.fetch_val("""INSERT INTO registers (name, standard, mode, restricted, date_column, closed_column, capa_view)
                          VALUES (%s, 'ifs', 'sync', %s, 'Датум', 'Затворено', true) RETURNING id""", (name, restricted))
    sid = db.fetch_val("""INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title)
                          VALUES (%s, %s, %s, 'Log') RETURNING id""", (rid, f"file{rid:020d}", f"{name}.xlsx"))
    for i, (occurred, closed, eff) in enumerate(rows, start=2):
        cells = [["Датум", occurred.isoformat()], ["Затворено", closed or ""], ["Ефективност проверена", eff]]
        db.execute("""INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells, occurred_on,
                          closed_value) VALUES (%s, %s, 'Log', %s, %s, %s, %s)""",
                   (rid, sid, i, json.dumps(cells), occurred, closed))
    return rid


@pytest.fixture
def data(app):
    uid = _uid(app)
    with app.app_context():
        with db.tx():
            _register("NC регистар", False, [(D25, "20.03.2025", "Да"), (dt.date(2025, 5, 2), None, "")])
            _register("Здравствени книшки", True, [(D25, None, "")])
            did = db.fetch_val("""INSERT INTO activity_definitions (standard, source, source_ref, title, periodicity,
                                      is_active, responsible_user_id, confirmed_by, confirmed_at, anchor_date)
                                  VALUES ('ifs', 'tab', 'x', 'Проверка', 'monthly', true, %s, %s, now(), %s)
                                  RETURNING id""", (uid, uid, D25))
            db.execute("INSERT INTO activity_tasks (definition_id, due_on) VALUES (%s, %s), (%s, %s)",
                       (did, D25, did, dt.date(2025, 4, 10)))
            db.execute("""UPDATE activity_tasks SET status = 'done', evidence_kind = 'link', evidence_ref = 'https://x',
                              done_by = %s, done_at = now() WHERE due_on = %s""", (uid, D25))
            db.execute("""INSERT INTO audits (year, planned_month, standard, area, auditor_id) VALUES
                              (2025, 3, 'ifs', 'Хигиена', %s), (2025, 9, 'ifs', 'Набавки', %s)""", (uid, uid))
            content = b"%PDF-1.4 procedura"
            sha = hashlib.sha256(content).hexdigest()
            db.execute("INSERT INTO stored_files (sha256, size_bytes, mime_type, content) VALUES (%s, %s, %s, %s)",
                       (sha, len(content), "application/pdf", content))
            doc = db.fetch_val("INSERT INTO documents (original_code, title, standard) VALUES ('PR-01', 'Процедура', "
                               "'ifs') RETURNING id")
            vid = db.fetch_val("""INSERT INTO document_versions (document_id, version_label, status, change_type,
                                      approved_on, approved_by, effective_from, review_due)
                                  VALUES (%s, '02', 'active', 'initial', %s, %s, %s, %s) RETURNING id""",
                               (doc, dt.date(2024, 1, 1), uid, dt.date(2024, 1, 1), dt.date(2099, 1, 1)))
            db.execute("""INSERT INTO document_files (document_version_id, drive_file_id, file_name, frozen_pdf_sha256,
                              frozen_at) VALUES (%s, 'drivefile0000000001', 'PR-01.docx', %s, now())""", (vid, sha))
        db.close_conn()
    return {"uid": uid, "sha": sha}


def _compute(app, email):
    with app.test_request_context():
        g.user = db.fetch_one("SELECT * FROM users WHERE email = %s", (email,))
        try:
            return K.compute("ifs", 2025)["kpis"]
        finally:
            db.close_conn()


def test_kpis_from_real_records_only(admin_client, app, data):
    k = _compute(app, "admin@ilios.mk")
    assert k["K1"]["value"] == 100.0 and k["K1"]["n"] == 1
    assert k["K3"]["value"] == 3 and sum(k["K3"]["months"]) == 3        # администраторот ги гледа ограничените
    assert k["K4"]["value"] == 10 and k["K5"]["value"] == 100.0
    assert k["K11"]["value"] == 50.0 and k["K14"]["value"] == 0.0 and k["K14"]["n"] == 2
    assert k["K7"]["value"] is None and k["K9"]["value"] is None          # нема записи → нема податоци, не 0
    page = admin_client.get("/kpi/?standard=ifs&year=2025").get_data(as_text=True)
    assert "нема податоци" in page and "Методологија" in page and "K13" in page
    _as_user(admin_client, "revizor@ilios.mk", "auditor")
    assert _compute(app, "revizor@ilios.mk")["K3"]["value"] == 2         # без ограничениот регистар
    assert "Ограничените регистри" in admin_client.get("/kpi/?standard=ifs&year=2025").get_data(as_text=True)


def test_targets_and_method_confirmations_are_append_only(admin_client, app, data):
    r = post(admin_client, "/kpi/target", {"code": "K11", "standard": "ifs", "year": "2025", "target": "90",
                                           "direction": "min"}, page="/kpi/?standard=ifs&year=2025")
    assert r.status_code == 302
    post(admin_client, "/kpi/confirm", {"code": "K11", "standard": "ifs", "year": "2025"},
         page="/kpi/?standard=ifs&year=2025")
    page = admin_client.get("/kpi/?standard=ifs&year=2025").get_data(as_text=True)
    assert "не е постигната" in page and "методологијата ја потврди" in page
    assert post(admin_client, "/kpi/target", {"code": "K99", "standard": "ifs", "year": "2025", "target": "1",
                                              "direction": "min"}, page="/kpi/").status_code == 302
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM kpi_targets") == 1
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action IN ('kpi.target_set', 'kpi.method_confirmed')") == 2
        for q in ("UPDATE kpi_targets SET target = 1", "DELETE FROM kpi_confirmations", "TRUNCATE kpi_targets"):
            with pytest.raises(psycopg.errors.RaiseException), db.tx():
                db.execute(q)
        db.close_conn()


def _pack(client, **extra):
    r = post(client, "/kpi/pack", {"standard": "ifs", "year": "2025", **extra}, page="/kpi/pack")
    assert r.status_code == 200 and r.mimetype == "application/zip", r.get_data(as_text=True)[:300]
    return zipfile.ZipFile(io.BytesIO(r.data))


def test_audit_pack_contents_hashes_and_restricted(admin_client, app, data):
    z = _pack(admin_client)
    names = z.namelist()
    assert {"index.xlsx", "index.html"} <= set(names)
    doc = next(n for n in names if n.startswith("dokumenti/"))
    assert hashlib.sha256(z.read(doc)).hexdigest() == data["sha"]
    assert any("Здравствени" in n for n in names) and any("NC регистар" in n for n in names)
    assert data["sha"] in z.read("index.html").decode()
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'audit_pack.built'") == 1
    _as_user(admin_client, "revizor2@ilios.mk", "auditor")                 # одговор 11б: и ревизорот
    z = _pack(admin_client)
    assert not any("Здравствени" in n for n in z.namelist())
    assert "Ограничените регистри не се вклучени" in z.read("index.html").decode()
    assert not _pack(admin_client, process="НЕПОСТОИ").namelist().count(doc)   # процесот ги филтрира документите


def test_bad_year_is_a_message_not_500(admin_client, data):
    assert admin_client.get("/kpi/?year=abc").status_code == 200
    r = post(admin_client, "/kpi/pack", {"standard": "ifs", "year": "9999"}, page="/kpi/pack")
    assert r.status_code == 302


def test_k10_uses_the_decision_column_not_the_decision_number(admin_client, app, data):
    from app import settings_store
    with app.app_context():
        with db.tx():
            rid = db.fetch_val("INSERT INTO registers (name, standard, mode, date_column) VALUES ('I2', 'ifs', 'sync', "
                               "'Датум на прием') RETURNING id")
            sid = db.fetch_val("INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title) "
                               "VALUES (%s, 'file000000000000i2', 'I2.xlsx', 'прием') RETURNING id", (rid,))
            for i, dec in enumerate(("Прифатено", "Одбиено"), start=2):
                cells = [["одлука за прием број", f"ODL-{i}"], ["Одлука за прием", dec]]
                db.execute("INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells, "
                           "occurred_on) VALUES (%s, %s, 'прием', %s, %s, %s)", (rid, sid, i, json.dumps(cells), D25))
            settings_store.save({"purchasing.receipts_register": rid}, None)
        db.close_conn()
    k = _compute(app, "admin@ilios.mk")["K10"]
    assert k["value"] == 50.0 and k["n"] == 2
