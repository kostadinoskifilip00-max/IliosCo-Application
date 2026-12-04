"""ФАЗА 9: GlobalG.A.P. — контроли, култури, KPI и шифрарник на парцели врз синхронизирани регистри."""
from __future__ import annotations

import io

import psycopg
import pytest
from openpyxl import Workbook

from app import db, gg, settings_store
from app import registers as R
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, login, post
from tests.fakes import XLSX
from tests.test_documents import _as_user

H = ["Датум", "Модул", "Сектор", "Култура"]
G6 = {
    "ЗАПИС ЗА  ОТКОС ": [["Датум на берба", "Лот", "Модул", "Сектор", "Температура ≤4°C (ДА/НЕ)"],
                         ["05.09.2025", "L1", "М1", "С1", "ДА"], ["10.09.2025", "L2", "М1", "С1", "НЕ"]],
    "заштита ": [H + ["Препарат", "Активна материја", "Каренца (денови)"],
                 ["01.09.2025", "М1", "С1", "рукола", "Препарат А", "АМ1", "7"]],
    "Садење ": [H[:3] + ["Култура (рукола/спанаќ/радичио)"], ["15.08.2025", "М1", "С1", "рукола"]],
    "ЗАПИС - Продажба ": [["Датум на испорака", "Лот", "Купувач"], ["06.09.2025", "L1", "Купувач 1"],
                          ["11.09.2025", "L9", "Купувач 2"]],
    "Наводнување ": [H[:3] + ["Количина вода (m3)"], ["02.09.2025", "М1", "С1", "12,5"]],
}
PPP = {
    "Набљудување ": [["Датум", "Култура", "сектор", "Достигнат праг (Да/Не)"], ["20.08.2025", "рукола", "С1", "Да"]],
    "PPP Одлука": [["Датум", "Култура", "сектор", "Применет PPP (производ)", "Каренца (денови)", "Датум на апликација"],
                   ["01.09.2025", "рукола", "С1", "Препарат Б", "3", "01.09.2025"],
                   ["03.09.2025", "рукола", "С2", "Препарат Б", "3", "03.09.2025"]],
}


def _book(tabs: dict) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in tabs.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


@pytest.fixture
def gg_data(admin_client, app, fake_google):
    google, _ids = fake_google
    files = {
        "ЕВИДЕНЦИСКИ ЛИСТИ - ГЛОБАЛ ГАП.xlsx": G6,
        "ПРЕСМЕТКИ ЗА ЗАШТИТА -PPP.xlsx": PPP,
        "Листа на препарати.xlsx": {"Sheet1": [["Products", "АКТИВНА СУПСТАНВА", "РЕГИСТРИРАНО ВО МКД /ЕУ"],
                                               ["Препарат Б", "АМ2", "ДА"]]},
        "ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx": {"Дневна проверка": [["Датум", "Сектор"], ["01.09.2025", "С1"],
                                                                 ["02.09.2025", "С1"]]},
        "Интерна проверка Глобал ГАП 2026.xlsx": {"P&Cs": [["Section", "Criteria"], ["Почва", "Критериум 1"],
                                                            ["#REF!", "Критериум 2"]]},
    }
    with app.app_context():
        settings_store.save({"periods.gg_start_month": 8, "periods.gg_season_end_month": 6}, None)
        for name, tabs in files.items():
            fid = google.add(name, XLSX, None)
            google.blobs[fid] = _book(tabs)
            for tab in tabs:
                date = {"ЗАПИС ЗА  ОТКОС ": "Датум на берба", "ЗАПИС - Продажба ": "Датум на испорака"}.get(
                    tab, "" if name.startswith(("Листа", "Интерна")) else "Датум")
                rid = R.save_register({"name": f"{name} / {tab}", "standard": "globalgap", "mode": "sync",
                                       "date_column": date}, None)
                R.add_source(rid, fid, tab, "1", google)
        res = R.sync(None, google, limit=None, budget_s=None)
        db.close_conn()
    assert res["errors"] == 0, res
    return google


def test_controls_kpis_and_crops(app, gg_data):
    with app.app_context():
        rec = gg.records()
        found = gg.controls(rec)
        kinds = sorted(f["kind"] for f in found)
        kpi = gg.kpis(rec, 2025, found)
        crops = gg.crops(rec)
        cps = gg.control_points(rec)
        db.close_conn()
    # L1 (05.09) е берен пред 08.09 (01.09 + 7 дена каренца); L2 е по каренцата, но на температура над 4°C.
    assert kinds.count("phi") == 1 and "05.09.2025" in next(f for f in found if f["kind"] == "phi")["detail"]
    assert kinds.count("temperature") == 1
    assert kinds.count("justification") == 1          # одлуката за С2 нема набљудување со праг
    assert kinds.count("product") == 1                # „Препарат А“ го нема во листата
    assert kinds.count("lot") == 1                    # испорака со лот L9 без откос
    assert "sector" not in kinds                      # празен шифрарник: нема проверка на сектор
    assert kpi["harvests"] == 2 and kpi["phi_ok"] == 50.0 and kpi["justified"] == 50.0
    assert kpi["water"] == [("С1", 12.5)] and kpi["checked_days"] == 2 and kpi["label"] == "2025/26"
    assert len(crops) == 1 and crops[0]["culture"] == "рукола" and str(crops[0]["last_harvest"]) == "2025-09-10"
    assert [{k: v for k, v in c.items() if k != "synced_at"} for c in cps] == [
        {"file": "Интерна проверка Глобал ГАП 2026.xlsx", "rows": 2, "broken_rows": 1}]
    assert cps[0]["synced_at"] is not None          # изворот (P&Cs) и кога е синхронизиран


def test_plots_registry_and_sector_check(admin_client, app, gg_data):
    assert post(admin_client, "/globalgap/plots", {"location": "Пластеници", "module": "М1", "sector": "С1"},
                page="/globalgap/").status_code == 302
    page = admin_client.get("/globalgap/").get_data(as_text=True)
    assert "С1" in page and "Активна" in page
    r = post(admin_client, "/globalgap/plots", {"module": "М1", "sector": "С1", "location": "Пластеници"},
             page="/globalgap/")
    assert "веќе постои" in admin_client.get(r.headers["Location"]).get_data(as_text=True)
    with app.app_context():
        assert [f for f in gg.controls(gg.records()) if f["kind"] == "sector" and "С2" in f["detail"]]
        db.close_conn()
    pid = _sql(app, "SELECT id FROM gg_plots")[0]["id"]
    assert post(admin_client, f"/globalgap/plots/{pid}/toggle", page="/globalgap/").status_code == 302
    assert _sql(app, "SELECT active FROM gg_plots")[0]["active"] is False
    assert _sql(app, "SELECT count(*) n FROM audit_log WHERE action LIKE 'gg.plot_%%'")[0]["n"] == 2
    with app.app_context(), pytest.raises(psycopg.errors.RaiseException):
        db.execute("DELETE FROM gg_plots")
    with app.app_context(), pytest.raises(psycopg.errors.RaiseException):
        db.execute("UPDATE gg_plots SET sector = 'Друг'")


def test_findings_visible_only_to_quality_manager(admin_client, app, gg_data):
    _as_user(admin_client, "revizor@ilios.mk", "auditor")
    page = admin_client.get("/globalgap/").get_data(as_text=True)
    assert "берби со почитувана каренца" in page and "Берба пред истекот на каренцата" not in page
    assert "Додај парцела" not in page
    assert post(admin_client, "/globalgap/plots", {"sector": "С9"}, page="/globalgap/").status_code == 403
    post(admin_client, "/logout")
    login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _as_user(admin_client, "qm@ilios.mk", "quality_manager")
    page = admin_client.get("/globalgap/").get_data(as_text=True)
    assert "Берба пред истекот на каренцата" in page and "Официјалниот документ IFA v6 Smart не е доставен" not in page \
            and "се ажурира со плановите пред ревизија" in page


def test_season_unset_is_explicit(admin_client, app, gg_data):
    with app.app_context():
        settings_store.save({"periods.gg_start_month": None}, None)
        db.close_conn()
    page = admin_client.get("/globalgap/").get_data(as_text=True)
    assert "Сезоната за GlobalG.A.P. не е поставена" in page
