"""ФАЗА 4: календар на активности, центар за задачи, известувања."""
from __future__ import annotations

import datetime as dt

import psycopg
import pytest

from app import activities as Act
from app import db, settings_store, timefmt
from tests.conftest import post, set_root
from tests.test_documents import _as_user

D = dt.date


def test_occurrences_rules():
    # Дневно = пон–саб (прашање 5): 01.12.2026 е вторник, 06.12 е недела.
    days = Act.occurrences("daily", D(2026, 12, 1), D(2026, 12, 1), D(2026, 12, 7))
    assert D(2026, 12, 6) not in days and len(days) == 6
    # Двапати месечно (прашање 4): ден a и a+15.
    assert Act.occurrences("twice_monthly", D(2026, 1, 5), D(2026, 1, 1), D(2026, 2, 28)) == [
        D(2026, 1, 5), D(2026, 1, 20), D(2026, 2, 5), D(2026, 2, 20)]
    assert Act.occurrences("monthly", D(2026, 1, 31), D(2026, 1, 1), D(2026, 3, 31)) == [
        D(2026, 1, 31), D(2026, 2, 28), D(2026, 3, 31)]
    assert Act.occurrences("quarterly", D(2026, 1, 15), D(2026, 3, 1), D(2026, 12, 31)) == [
        D(2026, 4, 15), D(2026, 7, 15), D(2026, 10, 15)]
    assert Act.occurrences("event", D(2026, 1, 1), D(2026, 1, 1), D(2026, 12, 31)) == []
    assert Act.parse_periodicity("2хмесечно") == "twice_monthly"
    assert Act.parse_periodicity("по потреба /ако има") == "event"
    assert Act.parse_periodicity("дневно/ при косење , неделно на трактори") is None
    assert Act.parse_month_year("април 2027 ") == D(2027, 4, 30)
    assert Act.parse_month_year("октомври") is None        # без година: Боби ја додава (прашање 7)


def _link(fid):
    return {"v": "линк", "links": [f"https://drive.google.com/file/d/{fid}/view"]}


@pytest.fixture
def mm_tabs(fake_google):
    google, ids = fake_google
    google.sheets[ids["mm"]]["tabs"] += [
        {"title": "дневно", "rows": [["ID", "Назив", "Одговорен - според IFS", "Линк", "одговорни лица", "контрола"],
                                    ["F-05", "Чек-листа за хигиена", "оператор", _link(ids["f05"]), "Давор", "Боби"]]},
        {"title": "по потреба", "rows": [["ID", "назив", "одговорен", "линк", "одговорност за подготвка", "контрола"],
                                        ["PR-02", "Прием на суровини", "HACCP", "", "Боби", "Кико"]]},
        {"title": "при инциденти", "rows": [["ID", "назив"], ["НЕМА ДОКУМЕНТИ ЗА ИНЦИДЕНТИ"]]},
        {"title": "распоред на обврски ", "rows": [
            [], ["", "Шифра на документ", "име на документ", "Верзија", "КОЈ ПОПОЛНУВА", "КОГА ?", "КОЈ КОНТРОЛИРА",
                 "КОГА?", "КОЈ ВЕРИФИЦИРА?", "КОГА ?", "доказ за верификација"],
            ["1", "F-05", "Чек-листа за хигиена", "01", "Давор", "дневно", "Боби", "неделно", "", "", "потпис"],
            ["2", "PR-03", "Следливост", "01", "Боби", "2хмесечно", "Кико", "квартално", "", "", "записник"],
            ["3", "PR-04", "Хигиена", "03", "Давор", "кога ќе стигне", "", "", "", "", ""]]},
    ]
    return google, ids


def _setup(client, ids):
    set_root(client, ids["root"], ids["mm"])
    r = post(client, "/integration/run", page="/integration/")
    run_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
    post(client, f"/integration/runs/{run_id}/approve", {"note": "ок", "confirm": "yes"},
         page=f"/integration/runs/{run_id}")
    return post(client, "/calendar/propose", page="/calendar/definitions")


def _defs(app):
    with app.app_context():
        try:
            return db.fetch_all("SELECT * FROM activity_definitions ORDER BY id")
        finally:
            db.close_conn()


def _admin_id(app):
    with app.app_context():
        return db.fetch_val("SELECT id FROM users WHERE email = 'admin@ilios.mk'")


def test_propose_confirm_plan_and_close_with_evidence(admin_client, app, mm_tabs):
    _google, ids = mm_tabs
    assert _setup(admin_client, ids).status_code == 302
    defs = _defs(app)
    by = {(d["source"], d["code"], d["level"]): d for d in defs}
    # Табовите се главни (прашање 2): F-05 од „дневно“, не повторно од распоредот.
    assert ("tab", "F-05", "fill") in by and not any(k[0] == "raspored" and k[1] == "F-05" for k in by)
    assert by[("tab", "F-05", "fill")]["periodicity"] == "daily"
    assert by[("tab", "PR-02", "fill")]["periodicity"] == "event"
    assert by[("raspored", "PR-03", "fill")]["periodicity"] == "twice_monthly"
    assert by[("raspored", "PR-03", "control")]["periodicity"] == "quarterly"
    assert not any(k[1] == "PR-04" for k in by)           # „кога ќе стигне“: непрепознато, човек одлучува
    assert all(not d["is_active"] for d in defs)            # ништо не е активно без потврда (30.12)
    assert _setup(admin_client, ids).status_code == 302    # повторно: не дуплира
    assert len(_defs(app)) == len(defs)

    daily = by[("tab", "F-05", "fill")]
    today = timefmt.today()
    r = post(admin_client, f"/calendar/definitions/{daily['id']}/confirm",
             {"responsible_user_id": str(_admin_id(app)), "anchor_date": str(today - dt.timedelta(days=30))},
             page="/calendar/definitions")
    assert r.status_code == 302
    with app.app_context():
        tasks = db.fetch_all("SELECT * FROM activity_tasks WHERE definition_id = %s ORDER BY due_on", (daily["id"],))
    assert tasks and tasks[0]["due_on"] >= today          # минатите рокови не стануваат задоцнети задачи
    assert all(t["due_on"].weekday() < 6 for t in tasks)
    tid = tasks[0]["id"]

    page = admin_client.get("/tasks/").get_data(as_text=True)
    assert "Чек-листа за хигиена" in page and "задачи</a>" in page   # известување во заглавјето
    r = post(admin_client, f"/tasks/{tid}", {"evidence_kind": ""}, page=f"/tasks/{tid}", follow_redirects=True)
    assert "без доказ" in r.get_data(as_text=True)
    r = post(admin_client, f"/tasks/{tid}", {"evidence_kind": "link", "evidence_link": "http://x"}, page=f"/tasks/{tid}",
             follow_redirects=True)
    assert "https://" in r.get_data(as_text=True)
    r = post(admin_client, f"/tasks/{tid}", {"evidence_kind": "link",
             "evidence_link": "https://drive.google.com/file/d/abc/view"}, page=f"/tasks/{tid}")
    assert r.status_code == 302
    with app.app_context():
        t = db.fetch_one("SELECT * FROM activity_tasks WHERE id = %s", (tid,))
        assert t["status"] == "done" and t["done_by"]
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'task.done'") == 1
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute("UPDATE activity_tasks SET note = 'x' WHERE id = %s", (tid,))
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute("DELETE FROM activity_tasks WHERE id = %s", (tid,))

    # Деактивирање ги откажува идните отворени задачи, со причина.
    r = post(admin_client, f"/calendar/definitions/{daily['id']}/deactivate", {"reason": "погрешен прв рок"},
             page="/calendar/definitions?state=active")
    assert r.status_code == 302
    with app.app_context():
        st = {r["status"] for r in db.fetch_all("SELECT status FROM activity_tasks WHERE definition_id = %s",
                                                (daily["id"],))}
    assert st == {"done", "cancelled"}


def test_gg_skips_july_and_permissions(admin_client, app, mm_tabs):
    _google, ids = mm_tabs
    _setup(admin_client, ids)
    with app.app_context():
        with db.tx():
            settings_store.save({"periods.gg_start_month": 8, "periods.gg_season_end_month": 6}, None)
            did = db.fetch_val(
                """INSERT INTO activity_definitions (standard, source, source_ref, title, periodicity, anchor_date,
                       responsible_user_id, is_active, confirmed_by, confirmed_at)
                   VALUES ('globalgap', 'gg_list', 'x#1', 'Проверка', 'daily', %s, %s, true, %s, %s) RETURNING id""",
                (D(2026, 6, 25), _admin_id(app), _admin_id(app), dt.datetime(2026, 6, 25, tzinfo=dt.UTC)))
        Act.plan(None, def_id=did, today=D(2026, 7, 5))  # 30 дена пред крајот: и следната сезона
        months = {r["m"] for r in db.fetch_all(
            "SELECT DISTINCT extract(month FROM due_on)::int AS m FROM activity_tasks WHERE definition_id = %s", (did,))}
    assert 7 not in months and {6, 8} <= months           # GG: нема активности во јули (прашање 10)

    proposal = next(d for d in _defs(app) if not d["is_active"])
    _as_user(admin_client, "op@ilios.mk", "operator")
    r = post(admin_client, f"/calendar/definitions/{proposal['id']}/confirm",
             {"responsible_user_id": "1", "anchor_date": "2026-12-01"}, page="/tasks/")
    assert r.status_code == 403                             # операторот не потврдува


def test_document_controller_confirms_and_dashboard(admin_client, app, mm_tabs):
    _google, ids = mm_tabs
    _setup(admin_client, ids)
    d = next(d for d in _defs(app) if d["periodicity"] == "event")
    uid = _admin_id(app)
    _as_user(admin_client, "dc@ilios.mk", "document_controller")
    r = post(admin_client, f"/calendar/definitions/{d['id']}/confirm", {"responsible_user_id": str(uid)},
             page="/calendar/definitions")
    assert r.status_code == 302                             # Боби, прашање 12: и контролорот на документи
    assert _defs(app)[[x["id"] for x in _defs(app)].index(d["id"])]["is_active"]
    page = admin_client.get("/").get_data(as_text=True)
    assert "Активности и состојба" in page and "KPI и аналитика" in page  # прашање 14: показателите водат до модулот
