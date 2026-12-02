"""ФАЗА 6: лабораториски анализи — оценка само од одобрен критериум, заклучување по потврда."""
from __future__ import annotations

import hashlib
import io

import psycopg
import pytest
from openpyxl import load_workbook

from app import db
from app import laboratory as L
from tests.conftest import post
from tests.test_documents import _as_user


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def _analysis(client, **extra):
    data = {"category": "water", "subject": "Бунар 1", "sampled_on": "2026-04-02", "analysed_on": "2026-04-05",
            "laboratory": "Лаб А", "report_no": "ИX-26-001", **extra}
    r = post(client, "/laboratory/new", data, page="/laboratory/new")
    assert r.status_code == 302, r.get_data(as_text=True)
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def _result(client, aid, parameter, value, unit="mg/l"):
    return post(client, f"/laboratory/{aid}/results", {"parameter": parameter, "value_text": value, "unit": unit},
                page=f"/laboratory/{aid}")


def _criterion(client, parameter="Нитрати", unit="mg/l", lo="", hi="50", approve=True, category=""):
    post(client, "/laboratory/criteria", {"parameter": parameter, "unit": unit, "min_value": lo, "max_value": hi,
                                          "category": category, "source_note": "Спецификација на бунар, т. 3"},
         page="/laboratory/criteria")
    cid = _sql(client.application, "SELECT max(id) AS id FROM lab_criteria")[0]["id"]
    if approve:
        post(client, f"/laboratory/criteria/{cid}/approve", page="/laboratory/criteria")
    return cid


def _results(app, aid):
    return {r["parameter"]: r for r in _sql(app, "SELECT * FROM lab_results WHERE analysis_id = %s ORDER BY id", aid)}


def test_parse_number():
    assert L.parse_number("0,05") == "0.05" and L.parse_number(" 12 ") == "12"
    assert L.parse_number("<0,01") is None and L.parse_number("не е детектирано") is None


def test_grading_only_with_approved_criterion_and_regrade_on_confirm(admin_client, app):
    aid = _analysis(admin_client)
    _result(admin_client, aid, "Нитрати", "40")
    assert _results(app, aid)["Нитрати"]["conformity"] is None            # нема критериум: неоценето
    cid = _criterion(admin_client, approve=False)
    _result(admin_client, aid, "нитрати ", "60")                           # нацрт критериум: пак неоценето
    assert all(r["conformity"] is None for r in _results(app, aid).values())
    post(admin_client, f"/laboratory/criteria/{cid}/approve", page="/laboratory/criteria")
    _result(admin_client, aid, "Хлориди", "0,05")                          # нема критериум за хлориди
    _result(admin_client, aid, "Нитрати", "<1")                            # текст: неоценето
    r = post(admin_client, f"/laboratory/{aid}/confirm", page=f"/laboratory/{aid}")
    assert r.status_code == 302
    rows = _sql(app, "SELECT parameter, value_text, conformity, criterion_id FROM lab_results WHERE analysis_id = %s "
                     "ORDER BY id", aid)
    assert [(x["value_text"], x["conformity"]) for x in rows] == [
        ("40", "conforming"), ("60", "non_conforming"), ("0,05", None), ("<1", None)]
    page = admin_client.get("/laboratory/warnings").get_data(as_text=True)
    assert "Бунар 1" in page and "60" in page
    assert _sql(app, "SELECT count(*) AS n FROM audit_log WHERE action = 'lab.analysis_confirmed'")[0]["n"] == 1


def test_category_specific_criterion_wins(admin_client, app):
    _criterion(admin_client, hi="50")
    _criterion(admin_client, hi="10", category="water")
    aid = _analysis(admin_client)
    _result(admin_client, aid, "Нитрати", "20")
    assert _results(app, aid)["Нитрати"]["conformity"] == "non_conforming"
    other = _analysis(admin_client, category="final_product")
    _result(admin_client, other, "Нитрати", "20")
    assert _results(app, other)["Нитрати"]["conformity"] == "conforming"


def test_db_rules(admin_client, app):
    cid = _criterion(admin_client)
    aid = _analysis(admin_client)
    _result(admin_client, aid, "Нитрати", "40")
    with app.app_context():
        # Оценка поставена „рачно“ без критериум ја пресметува тригерот одново.
        db.execute("INSERT INTO lab_results (analysis_id, parameter, value_text, value_num, unit, conformity) "
                   "VALUES (%s, 'Мирис', 'нема', NULL, '', 'conforming')", (aid,))
        assert db.fetch_val("SELECT conformity FROM lab_results WHERE parameter = 'Мирис'") is None
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute("UPDATE lab_criteria SET max_value = 99 WHERE id = %s", (cid,))
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute("UPDATE lab_results SET value_text = '1' WHERE analysis_id = %s", (aid,))
        db.close_conn()
    post(admin_client, f"/laboratory/{aid}/confirm", page=f"/laboratory/{aid}")
    with app.app_context():
        for q in ("DELETE FROM lab_results WHERE analysis_id = %s", "DELETE FROM lab_analyses WHERE id = %s",
                  "UPDATE lab_analyses SET laboratory = 'друга' WHERE id = %s",
                  "INSERT INTO lab_results (analysis_id, parameter, value_text) VALUES (%s, 'X', '1')"):
            with pytest.raises(psycopg.errors.RaiseException):
                db.execute(q, (aid,))
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute("TRUNCATE lab_results")
        db.close_conn()
    r = _result(admin_client, aid, "Нитрати", "1")
    assert r.status_code == 302 and _sql(app, "SELECT count(*) AS n FROM lab_results WHERE value_text = '1'")[0]["n"] == 0


def test_report_copy_and_export(admin_client, app, fake_google):
    google, ids = fake_google
    google.blobs[ids["pr02"]] = b"%PDF-1.4 lab report"
    aid = _analysis(admin_client, drive=f"https://drive.google.com/file/d/{ids['pr02']}/view")
    a = _sql(app, "SELECT report_sha256, drive_file_id FROM lab_analyses WHERE id = %s", aid)[0]
    assert a["report_sha256"] == hashlib.sha256(b"%PDF-1.4 lab report").hexdigest() and a["drive_file_id"] == ids["pr02"]
    assert admin_client.get(f"/laboratory/{aid}/report").data == b"%PDF-1.4 lab report"
    _result(admin_client, aid, "Нитрати", "40")
    _result(admin_client, aid, "Хлориди", "3")
    _analysis(admin_client, category="soil", sampled_on="2025-10-01", analysed_on="")
    r = admin_client.get("/laboratory/export.xlsx?category=water")
    ws = load_workbook(io.BytesIO(r.data)).active
    assert [c.value for c in ws[1]][:3] == ["Бр.", "Категорија", "Предмет / место"] and ws.max_row == 3


def test_permissions(admin_client, app):
    cid = _criterion(admin_client, approve=False)
    aid = _analysis(admin_client)
    _result(admin_client, aid, "Нитрати", "40")
    _as_user(admin_client, "lab@ilios.mk", "department_responsible")
    assert admin_client.get("/laboratory/").status_code == 200
    assert post(admin_client, f"/laboratory/{aid}/confirm", page="/laboratory/").status_code == 403
    assert post(admin_client, f"/laboratory/criteria/{cid}/approve", page="/laboratory/").status_code == 403
    assert _result(admin_client, aid, "Хлориди", "3").status_code == 302          # внесува, не одобрува
    assert _sql(app, "SELECT confirmed_at FROM lab_analyses WHERE id = %s", aid)[0]["confirmed_at"] is None


def test_auditor_reads_only(admin_client, app):
    _analysis(admin_client)
    _as_user(admin_client, "rev@ilios.mk", "auditor")
    assert admin_client.get("/laboratory/").status_code == 200
    assert admin_client.get("/laboratory/new").status_code == 403
    assert post(admin_client, "/laboratory/criteria", {"parameter": "X", "max_value": "1", "source_note": "s"},
                page="/laboratory/").status_code == 403


def test_second_active_criterion_needs_retire_first(admin_client, app):
    old = _criterion(admin_client, hi="50")
    new = _criterion(admin_client, hi="40")                       # одобрувањето се одбива со порака
    assert _sql(app, "SELECT approved_at FROM lab_criteria WHERE id = %s", new)[0]["approved_at"] is None
    post(admin_client, f"/laboratory/criteria/{old}/retire", {"reason": "нов пропис"}, page="/laboratory/criteria")
    post(admin_client, f"/laboratory/criteria/{new}/approve", page="/laboratory/criteria")
    assert _sql(app, "SELECT approved_at FROM lab_criteria WHERE id = %s", new)[0]["approved_at"] is not None
