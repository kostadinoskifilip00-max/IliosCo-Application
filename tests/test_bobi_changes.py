"""Промени по одговорите на ревизорот (02.12.2026): е-пошта, година за прегледи, „дневно - неделно“,
одобрени статуси од паѓачкото мени во I3, премин на лабораторијата од 2027."""
from __future__ import annotations

import datetime as dt

import pytest

from app import activities as Act
from app import db, mail, timefmt
from app import purchasing as P
from tests.conftest import post
from tests.test_activities import _setup as act_setup
from tests.test_activities import mm_tabs  # noqa: F401  (фикстура)
from tests.test_purchasing import _reg
from tests.test_purchasing import _setup as purchasing_setup


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def test_parsers():
    assert Act.parse_periodicities("дневно - неделно") == ["daily", "weekly"]
    assert Act.parse_periodicities("неделно") == ["weekly"]
    assert Act.parse_periodicities("дневно / месечно") == []          # друга комбинација: човек одлучува
    assert Act.parse_periodicities("дневно/ при косење , неделно на трактори, месечно - интерен сервис") == [
        "daily", "weekly", "monthly"]
    assert Act.parse_month_year("април") is None
    assert Act.parse_month_year("април", Act.REVIEW_YEAR_DEFAULT) == dt.date(2026, 4, 30)
    assert Act.parse_month_year("април 2027", Act.REVIEW_YEAR_DEFAULT) == dt.date(2027, 4, 30)


def test_daily_weekly_becomes_two_proposals(admin_client, app, mm_tabs):  # noqa: F811
    google, ids = mm_tabs
    tab = next(t for t in google.sheets[ids["mm"]]["tabs"] if t["title"].startswith("распоред"))
    tab["rows"].append(["4", "EL-PAK-SRE-008", "Средства за пакување", "01", "Давор", "дневно - неделно",
                        "", "", "", "", ""])
    act_setup(admin_client, ids)
    rows = _sql(app, "SELECT periodicity FROM activity_definitions WHERE code = 'EL-PAK-SRE-008' ORDER BY periodicity")
    assert [r["periodicity"] for r in rows] == ["daily", "weekly"]
    post(admin_client, "/calendar/propose", page="/calendar/definitions")          # повторно: нема дупликати
    assert len(_sql(app, "SELECT 1 FROM activity_definitions WHERE code = 'EL-PAK-SRE-008'")) == 2


class FakeSMTP:
    sent: list = []  # noqa: RUF012  (собира пораки во тестот)

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        assert password == "app-password"

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def test_mail_disabled_is_explicit(admin_client, app):
    page = admin_client.get("/admin/settings").get_data(as_text=True)
    assert "Е-поштата е исклучена" in page
    r = post(admin_client, "/admin/settings/mail-test", page="/admin/settings")
    assert r.status_code == 302
    assert "Е-поштата е исклучена" in admin_client.get("/admin/settings").get_data(as_text=True)


def test_mail_test_and_daily_digest_once(admin_client, app, monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    app.config.update(SMTP_USER="noreply@iliosco.mk", SMTP_PASSWORD="app-password", MAIL_FROM="noreply@iliosco.mk")
    post(admin_client, "/admin/settings/mail-test", page="/admin/settings")
    assert len(FakeSMTP.sent) == 1 and FakeSMTP.sent[0]["To"] == "admin@ilios.mk"
    today = timefmt.today()
    with app.app_context():
        uid = db.fetch_val("SELECT id FROM users WHERE email = 'admin@ilios.mk'")
        with db.tx():
            did = db.fetch_val("""INSERT INTO activity_definitions (standard, source, source_ref, title, level, periodicity,
                                      responsible_user_id, anchor_date, is_active, confirmed_by, confirmed_at)
                                  VALUES ('ifs', 'tab', 'дневно#2', 'Чек-листа', 'fill', 'weekly', %s, %s, true, %s, now())
                                  RETURNING id""", (uid, today, uid))
            db.execute("INSERT INTO activity_tasks (definition_id, due_on) VALUES (%s, %s), (%s, %s)",
                       (did, today - dt.timedelta(days=2), did, today + dt.timedelta(days=3)))
        first = mail.send_digests(today)
        second = mail.send_digests(today)
        db.close_conn()
    assert first["sent"] == 1 and second["sent"] == 0 and "веќе испратен" in second["skipped"]
    body = FakeSMTP.sent[-1].get_content()
    assert "Задоцнети задачи: 1" in body and "app-password" not in body
    acts = [r["action"] for r in _sql(app, "SELECT action FROM audit_log WHERE action LIKE 'mail.%%' ORDER BY id")]
    assert acts == ["mail.sent", "mail.sent"]


class StubSheets:
    """I3 со паѓачко мени во колоната „Статус“ (само читање)."""

    def spreadsheet_tabs(self, fid):
        return [{"title": "Supplier_Profile"}]

    def sheet_grids(self, fid, titles, max_rows=5000):
        return {"Supplier_Profile": [[{"v": "Добавувач"}, {"v": "Статус"}]]}

    def validation_lists(self, fid, rng):
        assert rng == "'Supplier_Profile'!B2:B500"
        return [["Одобрен", "Условно одобрен", "Одбиен"]]


def test_i3_dropdown_statuses_define_approved(admin_client, app):
    purchasing_setup(admin_client, app)
    with app.app_context():
        assert all(s["approved"] is None for s in P.suppliers().values())     # уште не е прочитано
        user = db.fetch_one("SELECT * FROM users WHERE email = 'admin@ilios.mk'")
        res = P.refresh_statuses(StubSheets(), user)
        sup = P.suppliers()
        db.close_conn()
    assert res["values"] == ["Одбиен", "Одобрен", "Условно одобрен"]
    by_name = {s["name"]: s["approved"] for s in sup.values()}
    assert by_name["Агро Плус ДООЕЛ"] is True and by_name["Семе Ко"] is False      # „Условно“ не е од менито
    page = admin_client.get("/purchasing/suppliers").get_data(as_text=True)
    assert "Одбиен, Одобрен, Условно одобрен" in page and "не е одобрен" in page and "„Одбиен“ не се смета" in page
    with app.app_context():
        db.execute("UPDATE register_records SET cells = replace(cells::text, '\"Одобрен\"', '\"Одбиен\"')::jsonb "
                   "WHERE cells::text LIKE '%%Агро Плус ДООЕЛ%%' AND cells::text LIKE '%%Статус%%'")
        assert {s["name"]: s["approved"] for s in P.suppliers().values()}["Агро Плус ДООЕЛ"] is False
        db.close_conn()


def test_lab_flags_i4_rows_after_switch(admin_client, app):
    rid = _reg(app, "I4 Регистар на анализи", {"Вода_Бунари": [[("Датум", "15.12.2026")], [("Датум", "05.01.2027")]]})
    with app.app_context():
        with db.tx():
            db.execute("UPDATE registers SET date_column = 'Датум' WHERE id = %s", (rid,))
            db.execute("UPDATE register_records SET occurred_on = CASE WHEN row_number = 2 THEN DATE '2026-12-15' "
                       "ELSE DATE '2027-01-05' END WHERE register_id = %s", (rid,))
        db.close_conn()
    page = admin_client.get("/laboratory/").get_data(as_text=True)
    assert "01.01.2027" in page and "Внесено во I4 по преминот: 1 редови" in page


@pytest.mark.parametrize("name", ["I4 Регистар на анализи"])
def test_lab_says_when_i4_not_synced(admin_client, app, name):
    with app.app_context():
        with db.tx():
            db.execute("INSERT INTO registers (name, standard, mode) VALUES (%s, 'ifs', 'external')", (name,))
        db.close_conn()
    assert "Проверката на I4 не е можна" in admin_client.get("/laboratory/").get_data(as_text=True)
