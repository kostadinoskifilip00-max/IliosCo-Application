"""Регресиски тестови за наодите од независниот преглед на фазите 4–9 (поправени)."""
from __future__ import annotations

import datetime as dt
import io
import time

import pytest

from app import activities as Act
from app import db, gg, settings_store, timefmt
from app import doccontrol as D
from app import laboratory as L
from tests.conftest import post
from tests.fakes import XLSX
from tests.test_activities import _admin_id, _defs, _setup, mm_tabs  # noqa: F401
from tests.test_audits import _checklist, _plan
from tests.test_documents import _as_user, _doc, _import, _run, _with_content
from tests.test_laboratory import _analysis, _criterion, _result, _results

d8 = dt.date


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def _mk_def(app, standard="ifs", periodicity="daily", anchor=None, confirmed=None, title="Активност"):
    with app.app_context():
        uid = db.fetch_val("SELECT id FROM users ORDER BY id LIMIT 1")
        did = db.fetch_val(
            """INSERT INTO activity_definitions (standard, source, source_ref, title, periodicity, anchor_date,
                   responsible_user_id, is_active, confirmed_by, confirmed_at)
               VALUES (%s, 'tab', 'x#1', %s, %s, %s, %s, true, %s, %s) RETURNING id""",
            (standard, title, periodicity, anchor, uid, uid, confirmed))
        db.close_conn()
    return did


# ------------------------------------------------------------------ Фаза 4
def test_reconfirm_after_deactivate_creates_tasks(admin_client, app, mm_tabs):  # noqa: F811
    _g, ids = mm_tabs
    _setup(admin_client, ids)
    daily = next(d for d in _defs(app) if d["periodicity"] == "daily")
    form = {"responsible_user_id": str(_admin_id(app)), "anchor_date": str(timefmt.today())}
    post(admin_client, f"/calendar/definitions/{daily['id']}/confirm", form, page="/calendar/definitions")
    n1 = _sql(app, "SELECT count(*) n FROM activity_tasks WHERE status = 'open'")[0]["n"]
    post(admin_client, f"/calendar/definitions/{daily['id']}/deactivate", {"reason": "грешка"},
         page="/calendar/definitions?state=active")
    post(admin_client, f"/calendar/definitions/{daily['id']}/confirm", form, page="/calendar/definitions")
    n2 = _sql(app, "SELECT count(*) n FROM activity_tasks WHERE status = 'open'")[0]["n"]
    assert n1 > 0 and n2 == n1


def test_codeless_proposal_is_not_duplicated(app):
    with app.app_context():
        d = {"standard": "globalgap", "source": "gg_list", "source_ref": "GG#5", "code": None, "title": "Дневна проверка",
             "level": "fill", "periodicity": "daily"}
        a, b = Act._insert(dict(d), {}), Act._insert(dict(d), {})
        n = db.fetch_val("SELECT count(*) FROM activity_definitions")
        db.close_conn()
    assert a and not b and n == 1


def test_first_task_uses_skopje_date(app, monkeypatch):
    monkeypatch.setenv("PGTZ", "UTC")
    # 02.12.2026 23:30 UTC = 03.12.2026 00:30 во Скопје
    did = _mk_def(app, anchor=d8(2026, 12, 1), confirmed=dt.datetime(2026, 12, 2, 23, 30, tzinfo=dt.UTC))
    with app.app_context():
        Act.plan(None, def_id=did, today=d8(2026, 12, 3))
        first = db.fetch_val("SELECT min(due_on) FROM activity_tasks WHERE definition_id = %s", (did,))
        db.close_conn()
    assert first == d8(2026, 12, 3)


def test_tasks_extend_daily_without_cli(admin_client, app, monkeypatch):
    did = _mk_def(app, anchor=d8(2026, 6, 1), confirmed=dt.datetime(2026, 6, 1, 8, tzinfo=dt.UTC))
    with app.app_context():
        Act.plan(None, def_id=did, today=d8(2026, 6, 1))
        db.close_conn()
    monkeypatch.setattr(Act, "_planned_on", None)
    monkeypatch.setattr(Act.timefmt, "today", lambda: d8(2026, 12, 15))
    assert admin_client.get("/tasks/").status_code == 200       # прво отворање денес: планирање
    last = _sql(app, "SELECT max(due_on) AS d FROM activity_tasks WHERE definition_id = %s", did)[0]["d"]
    assert last == d8(2027, 12, 31)
    runs = _sql(app, "SELECT count(*) AS n FROM audit_log WHERE action = 'activity.planned'")[0]["n"]
    monkeypatch.setattr(Act, "_planned_on", None)                # друг процес, истиот ден
    admin_client.get("/calendar/")
    assert _sql(app, "SELECT count(*) AS n FROM audit_log WHERE action = 'activity.planned'")[0]["n"] == runs == 1


# ------------------------------------------------------------------ Фаза 5А
def test_form_card_register_validated_and_restricted_hidden(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-01")
    with app.app_context():
        rid = db.fetch_val("INSERT INTO registers (name, standard, mode, restricted) VALUES "
                           "('I12 Здравствени книшки ТАЈНО', 'ifs', 'sync', true) RETURNING id")
        db.close_conn()
    r = post(admin_client, "/purchasing/forms", {"document": doc["public_id"], "register_id": "999999"},
             page="/purchasing/forms")
    assert r.status_code == 200 and "Регистарот не постои" in r.get_data(as_text=True)
    _as_user(admin_client, "odd@ilios.mk", "department_responsible")
    r = post(admin_client, "/purchasing/forms", {"document": doc["public_id"], "register_id": str(rid)},
             page="/purchasing/forms")
    assert "Регистарот не постои" in r.get_data(as_text=True)
    assert "ТАЈНО" not in admin_client.get("/purchasing/forms").get_data(as_text=True)


# ------------------------------------------------------------------ Фаза 6
def test_parse_number_macedonian_convention():
    p = L.parse_number
    assert (p("1.000"), p("1 000"), p("1.000,5"), p("0,5"), p("0.5"), p("12.5"), p("0.005"), p("12.500")) == \
        ("1000", "1000", "1000.5", "0.5", "0.5", "12.5", "0.005", "12500")
    assert p("<0,01") is None and p("٣") is None and p("nan") is None
    for bad in ("1,000.5", "1.5.3", "1.00,0.5"):
        with pytest.raises(D.DocError):
            p(bad)


def test_thousands_dot_graded_as_thousand(admin_client, app):
    aid = _analysis(admin_client, category="microbiology")
    _criterion(admin_client, parameter="E. coli", unit="cfu/g", hi="100")
    _result(admin_client, aid, "E. coli", "1.000", unit="cfu/g")
    rows = _sql(app, "SELECT value_num, conformity FROM lab_results ORDER BY id")
    assert rows[0]["value_num"] == 1000 and rows[0]["conformity"] == "non_conforming"


def test_unicode_digits_no_500(admin_client, app):
    aid = _analysis(admin_client)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    r = _result(admin_client, aid, "Нитрати", "٣")
    r2 = post(admin_client, "/laboratory/criteria", {"parameter": "X", "unit": "", "max_value": "٥", "source_note": "s"},
              page="/laboratory/criteria")
    assert r.status_code == 302 and r2.status_code in (200, 302)
    assert _results(app, aid)["Нитрати"]["conformity"] is None


def test_criterion_approve_and_retire_regrade_unconfirmed(admin_client, app):
    aid = _analysis(admin_client)
    _result(admin_client, aid, "Нитрати", "60")
    cid = _criterion(admin_client)                                     # одобрен ПОТОА
    assert _results(app, aid)["Нитрати"]["conformity"] == "non_conforming"
    post(admin_client, f"/laboratory/criteria/{cid}/retire", {"reason": "погрешен"}, page="/laboratory/criteria")
    assert _results(app, aid)["Нитрати"]["conformity"] is None


# ------------------------------------------------------------------ Фаза 7
def test_bad_due_date_is_a_message(admin_client, app):
    loc = _plan(admin_client, kind="recall_test", area="Тест").headers["Location"]
    aid = int(loc.rstrip("/").split("/")[-1])
    app.config["PROPAGATE_EXCEPTIONS"] = False
    r = post(admin_client, f"/audits/{aid}/findings", {"description": "x", "classification": "minor",
                                                       "due_date": "31/12/2026"}, page=f"/audits/{aid}")
    assert r.status_code == 302 and not _sql(app, "SELECT 1 FROM audit_findings")
    post(admin_client, f"/audits/{aid}/findings", {"description": "x", "classification": "minor",
                                                   "due_date": "31.12.2026"}, page=f"/audits/{aid}")
    f = _sql(app, "SELECT id, due_date FROM audit_findings")[0]
    assert f["due_date"] == d8(2026, 12, 31)
    r2 = post(admin_client, f"/audits/findings/{f['id']}", {"due_date": "x"}, page=f"/audits/findings/{f['id']}")
    assert r2.status_code in (200, 302)


def test_non_xlsx_checklist_is_a_message(admin_client, app, fake_google):
    google, ids = fake_google
    app.config["PROPAGATE_EXCEPTIONS"] = False
    pdf = google.add("чек-листа.pdf", "application/pdf", ids["root"])
    google.blobs[pdf] = b"%PDF-1.4 not a workbook"
    r = post(admin_client, "/audits/checklists", {"name": "A", "standard": "globalgap", "source": "xlsx", "drive": pdf},
             page="/audits/checklists")
    assert r.status_code in (200, 302) and "не е xlsx" in admin_client.get("/audits/checklists").get_data(as_text=True) \
        + r.get_data(as_text=True)
    empty = google.add("празна.xlsx", XLSX, ids["root"])
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "P&Cs"
    buf = io.BytesIO()
    wb.save(buf)
    google.blobs[empty] = buf.getvalue()
    r2 = post(admin_client, "/audits/checklists", {"name": "B", "standard": "globalgap", "source": "xlsx", "drive": empty},
              page="/audits/checklists")
    assert r2.status_code in (200, 302)


def test_audit_state_guards(admin_client, app, fake_google):
    google, ids = fake_google
    cid = _checklist(admin_client, google, ids)                         # чек-листа за GlobalG.A.P.
    _plan(admin_client, checklist=str(cid), standard="ifs")
    assert not _sql(app, "SELECT 1 FROM audits WHERE standard = 'ifs'")
    loc = _plan(admin_client, checklist=str(cid)).headers["Location"]
    aid = int(loc.rstrip("/").split("/")[-1])
    n0 = _sql(app, "SELECT count(*) n FROM audit_log")[0]["n"]
    post(admin_client, f"/audits/{aid}/answers", {}, page=f"/audits/{aid}")
    assert _sql(app, "SELECT status FROM audits WHERE id = %s", aid)[0]["status"] == "planned"
    assert _sql(app, "SELECT count(*) n FROM audit_log")[0]["n"] == n0
    for _ in range(2):
        post(admin_client, f"/audits/{aid}/findings", {"description": "Ист наод", "classification": "minor"},
             page=f"/audits/{aid}")
    assert _sql(app, "SELECT count(*) n FROM audit_findings WHERE description = 'Ист наод'")[0]["n"] == 1


# ------------------------------------------------------------------ Фаза 9
H = ["Датум", "Модул", "Сектор", "Култура"]


def _gg_rows(app, tabs: dict, copies: int = 1, reg_name="G"):
    with app.app_context():
        settings_store.save({"periods.gg_start_month": 8, "periods.gg_season_end_month": 6}, None)
        for tab, rows in tabs.items():
            rid = db.fetch_val("INSERT INTO registers (name, standard, mode) VALUES (%s, 'globalgap', 'sync') RETURNING id",
                               (f"{reg_name} {tab}",))
            for c in range(copies):
                sid = db.fetch_val("INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title) "
                                   "VALUES (%s, %s, %s, %s) RETURNING id", (rid, f"f{rid}-{c}", f"копија {c}.xlsx", tab))
                head = rows[0]
                for i, r in enumerate(rows[1:], start=2):
                    cells = [[h, v] for h, v in zip(head, r) if v]
                    od = dt.datetime.strptime(r[0], "%d.%m.%Y").date() if r[0] else None
                    db.execute("INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells, "
                               "occurred_on) VALUES (%s, %s, %s, %s, %s, %s)", (rid, sid, tab, i, db.jsonb(cells), od))
        db.close_conn()


def test_treatment_without_sector_is_reported(app):
    _gg_rows(app, {
        "ЗАПИС ЗА ОТКОС": [["Датум на берба", "Лот", "Модул", "Сектор"], ["03.09.2025", "L1", "М1", "С1"]],
        "заштита": [H + ["Препарат", "Каренца (денови)"], ["01.09.2025", "М1", "", "рукола", "Препарат А", "14"]],
    })
    with app.app_context():
        found = gg.controls(gg.records())
        db.close_conn()
    assert [f["kind"] for f in found] == ["no_sector"]


def test_three_copies_keep_distinct_refs(app):
    _gg_rows(app, {
        "Набљудување": [["Датум", "Култура", "сектор", "Достигнат праг (Да/Не)"], ["20.08.2025", "рукола", "С1", "Не"]],
        "PPP Одлука": [["Датум", "Култура", "сектор", "Применет PPP (производ)", "Каренца (денови)", "Датум на апликација"],
                       ["01.09.2025", "рукола", "С1", "Препарат Б", "3", "01.09.2025"]],
    }, copies=3, reg_name="G4")
    with app.app_context():
        found = gg.controls(gg.records())
        db.close_conn()
    refs = [f["ref"] for f in found if f["kind"] == "justification"]
    assert len(refs) == 3 and len(set(refs)) == 3                     # секоја копија е посебен запис (одговор 4)


def test_dateless_observation_and_nan_phi(admin_client, app):
    _gg_rows(app, {
        "Набљудување": [["Датум", "Култура", "сектор", "Достигнат праг (Да/Не)"], ["", "рукола", "С1", "Да"]],
        "PPP Одлука": [["Датум", "Култура", "сектор", "Применет PPP (производ)", "Каренца (денови)", "Датум на апликација"],
                       ["01.09.2025", "рукола", "С1", "Препарат Б", "3", "01.09.2025"]],
    })
    with app.app_context():
        kinds = [f["kind"] for f in gg.controls(gg.records())]
        db.execute("UPDATE register_records SET cells = replace(cells::text, '\"3\"', '\"nan\"')::jsonb")
        db.close_conn()
    assert "justification" in kinds and "obs_no_date" in kinds
    app.config["PROPAGATE_EXCEPTIONS"] = False
    assert admin_client.get("/globalgap/").status_code == 200


def test_controls_scale(admin_client, app):
    n = 1500
    with app.app_context():
        settings_store.save({"periods.gg_start_month": 8, "periods.gg_season_end_month": 6}, None)
        for tab, head, row in (
                ("ЗАПИС ЗА ОТКОС", ["Датум на берба", "Лот", "Модул", "Сектор"],
                 lambda i: [f"{i % 28 + 1:02d}.{i % 12 + 1:02d}.2026", f"L{i}", "М1", f"С{i % 20}"]),
                ("заштита", H + ["Препарат", "Каренца (денови)"],
                 lambda i: [f"{i % 28 + 1:02d}.{i % 12 + 1:02d}.2026", "М1", f"С{i % 20}", "рукола", "П", "7"])):
            rid = db.fetch_val("INSERT INTO registers (name, standard, mode) VALUES (%s, 'globalgap', 'sync') RETURNING id",
                               (tab,))
            sid = db.fetch_val("INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title) "
                               "VALUES (%s, %s, 'g6.xlsx', %s) RETURNING id", (rid, f"f{rid}", tab))
            for i in range(n):
                db.execute("INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells) "
                           "VALUES (%s, %s, %s, %s, %s)", (rid, sid, tab, i + 2, db.jsonb([list(x) for x in zip(head, row(i))])))
        db.close_conn()
    t = time.monotonic()
    r = admin_client.get("/globalgap/")
    el = time.monotonic() - t
    print(f"\n[GG perf] {n}x{n} -> {el:.2f}s")
    assert r.status_code == 200 and el < 5
