"""Регресиски тестови за последниот независен преглед (е-пошта, PDF, одговорите на ревизорот)."""
from __future__ import annotations

import datetime as dt
import threading
import time

import psycopg
import pytest

from app import activities as Act
from app import db, mail, timefmt
from app import pdf as P
from tests.conftest import csrf_of, post
from tests.test_audits import _plan
from tests.test_documents import _as_user


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def _exec(app, q, *a):
    with app.app_context():
        try:
            with db.tx():
                return db.execute(q, a)
        finally:
            db.close_conn()


class Smtp:
    calls: list = []  # noqa: RUF012
    sent: list = []  # noqa: RUF012
    fail = None

    def __init__(self, host, port, timeout=None):
        Smtp.calls.append((host, port, timeout))
        if Smtp.fail == "connect":
            raise TimeoutError("timed out")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        pass

    def login(self, u, p):
        pass

    def send_message(self, msg):
        Smtp.sent.append(msg)


@pytest.fixture
def smtp(app, monkeypatch):
    Smtp.calls, Smtp.sent, Smtp.fail = [], [], None
    monkeypatch.setattr(mail.smtplib, "SMTP", Smtp)
    app.config.update(SMTP_USER="noreply@iliosco.mk", SMTP_PASSWORD="app-password", MAIL_FROM="noreply@iliosco.mk")
    monkeypatch.setattr(Act, "_planned_on", None)
    monkeypatch.setattr(Act, "_digest_on", None)
    return Smtp


def _join():
    if Act._digest_thread:
        Act._digest_thread.join(10)


def _user_with_tasks(app, email):
    today = timefmt.today()
    with app.app_context():
        with db.tx():
            uid = db.fetch_val("SELECT id FROM users WHERE email = %s", (email,)) or db.fetch_val(
                "INSERT INTO users (email, full_name, password_hash) VALUES (%s, 'Корисник', 'x') RETURNING id", (email,))
            did = db.fetch_val("""INSERT INTO activity_definitions (standard, source, source_ref, title, level, periodicity,
                                      responsible_user_id, anchor_date, is_active, confirmed_by, confirmed_at)
                                  VALUES ('ifs', 'tab', 'x', %s, 'fill', 'weekly', %s, %s, true, %s, now())
                                  RETURNING id""", (f"Чек-листа {email}", uid, today, uid))
            db.execute("INSERT INTO activity_tasks (definition_id, due_on) VALUES (%s, %s)",
                       (did, today - dt.timedelta(days=2)))
        db.close_conn()
    return uid


# ------------------------------------------------------------------ е-пошта
def test_failed_digest_is_retried_same_day(admin_client, app, smtp):
    _user_with_tasks(app, "admin@ilios.mk")
    smtp.fail = "connect"
    with app.app_context():
        first = mail.send_digests()
        smtp.fail = None
        second = mail.send_digests()
        third = mail.send_digests()
        db.close_conn()
    assert first["failed"] == 1 and first["sent"] == 0
    assert second["sent"] == 1                        # повторен обид истиот ден
    assert third["sent"] == 0 and "веќе испратен" in third["skipped"]   # успешниот не двапати


def test_page_request_does_not_wait_for_smtp(admin_client, app, smtp, monkeypatch):
    for i in range(6):
        _user_with_tasks(app, f"u{i}@ilios.mk")

    class Slow(Smtp):
        def __init__(self, host, port, timeout=None):
            Smtp.calls.append((host, port, timeout))
            time.sleep(0.5)
            raise TimeoutError("timed out")
    monkeypatch.setattr(mail.smtplib, "SMTP", Slow)
    t = time.monotonic()
    r = admin_client.get("/")
    took = time.monotonic() - t
    _join()
    assert r.status_code == 200 and took < 2.0, took
    page = admin_client.get("/admin/settings").get_data(as_text=True)
    assert "неуспешни 6" in page


def test_digest_does_not_hold_audit_chain_lock(admin_client, app, smtp, monkeypatch):
    for i in range(3):
        _user_with_tasks(app, f"u{i}@ilios.mk")

    class Slow(Smtp):
        def __init__(self, host, port, timeout=None):
            time.sleep(1.0)
            raise TimeoutError("timed out")
    monkeypatch.setattr(mail.smtplib, "SMTP", Slow)

    def digest():
        with app.app_context():
            mail.send_digests()
            db.close_conn()
    th = threading.Thread(target=digest)
    th.start()
    time.sleep(1.5)                                  # првата грешка е веќе во Audit Trail
    with psycopg.connect(app.config["DATABASE_URL"], autocommit=True) as c:
        c.execute("SET lock_timeout = '700ms'")
        c.execute("INSERT INTO audit_log (actor_label, action) VALUES ('друг корисник', 'auth.login')")  # не чека
    th.join()


def test_digest_sent_even_when_planning_fails(admin_client, app, smtp):
    uid = _user_with_tasks(app, "admin@ilios.mk")
    _exec(app, """INSERT INTO activity_definitions (standard, source, source_ref, title, level, periodicity,
                      responsible_user_id, anchor_date, is_active, confirmed_by, confirmed_at)
                  VALUES ('globalgap', 'gg_list', 'x', 'GG', 'fill', 'weekly', %s, current_date, true, %s, now())""", uid, uid)
    page = admin_client.get("/").get_data(as_text=True)
    _join()
    assert "Задачите не се продолжија" in page and "Е-пошта:" in page
    assert len(smtp.sent) == 1


def test_concurrent_first_requests_send_once(admin_client, app, smtp):
    _user_with_tasks(app, "admin@ilios.mk")
    bar = threading.Barrier(8)

    def go():
        with app.app_context():
            try:
                bar.wait()
                mail.send_digests()
            finally:
                db.close_conn()
    ths = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert len(smtp.sent) == 1


def test_user_email_with_whitespace_is_a_message(admin_client):
    r = post(admin_client, "/admin/users/new", {"full_name": "Тест", "email": "a\tb@ilios.mk", "roles": ["operator"]},
             page="/admin/users/new")
    assert r.status_code == 200 and "валидна е-пошта" in r.get_data(as_text=True)


# ------------------------------------------------------------------ затворање наод
def test_crlf_filename_sanitized(admin_client, app, fake_google):
    aid = int(_plan(admin_client, kind="recall_test", area="Тест").headers["Location"].rstrip("/").split("/")[-1])
    post(admin_client, f"/audits/{aid}/findings", {"description": "Наод", "classification": "minor"}, page=f"/audits/{aid}")
    fid = _sql(app, "SELECT id FROM audit_findings ORDER BY id DESC LIMIT 1")[0]["id"]
    url = f"/audits/findings/{fid}"
    post(admin_client, url, {"nc_ref": "NCR-1"}, page=url)
    tok = csrf_of(admin_client.get(url).get_data(as_text=True))
    b = "XX"
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"csrf_token\"\r\n\r\n{tok}\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"comment\"\r\n\r\nok\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"document_file\"; filename*=UTF-8''a%0D%0Ab.pdf\r\n"
            f"Content-Type: application/pdf\r\n\r\nPDF\r\n--{b}--\r\n").encode()
    admin_client.post(f"{url}/close", data=body, content_type=f"multipart/form-data; boundary={b}")
    assert _sql(app, "SELECT close_document_name AS n FROM audit_findings WHERE id = %s", fid)[0]["n"] == "ab.pdf"
    assert admin_client.get(f"{url}/document").status_code == 200


# ------------------------------------------------------------------ периодичност
def test_periodicities_never_drop_or_reinterpret():
    assert Act.parse_periodicities("дневно - неделно") == ["daily", "weekly"]
    assert Act.parse_periodicities("дневно/ при косење, неделно на трактори, месечно - интерен сервис") == [
        "daily", "weekly", "monthly"]
    assert set(Act.parse_periodicities("дневно, неделно, годишно")) == {"daily", "weekly", "yearly"}
    assert set(Act.parse_periodicities("дневно, неделно, тримесечно")) == {"daily", "weekly", "quarterly"}
    assert set(Act.parse_periodicities("дневно, неделно, 2 х месечно")) == {"daily", "weekly", "twice_monthly"}
    assert Act.parse_periodicities("дневно / двонеделно") == []
    assert Act.parse_periodicities("дневно, неделно, полугодишно") == []
    assert Act.parse_periodicity("шестмесечно") is None and Act.parse_periodicity("тримесечно") == "quarterly"


# ------------------------------------------------------------------ I3 паѓачко мени
def test_one_of_range_is_qualified_and_read_fully():
    from app.google.client import GoogleClient
    c = GoogleClient.__new__(GoogleClient)
    asked = []

    def call(url, params=None, **kw):
        if url.endswith("values:batchGet"):
            asked.append(params["ranges"])
            return {"valueRanges": [{"values": [["Одобрен", "Условно", "Одбиен"]]}]}
        return {"sheets": [{"data": [{"rowData": [
            {"values": [{"dataValidation": {"condition": {"type": "ONE_OF_RANGE",
                                                           "values": [{"userEnteredValue": "=$H$1:$J$1"}]}}}]}]}]}]}
    c._call = call
    assert c.validation_lists("FILE", "'Supplier_Profile'!B2:B500") == [["Одобрен", "Условно", "Одбиен"]]
    assert asked == [["'Supplier_Profile'!$H$1:$J$1"]]


# ------------------------------------------------------------------ лабораторија I4
def test_i4_all_registers_and_restricted_hidden(admin_client, app):
    with app.app_context():
        with db.tx():
            for name, restricted in (("I4 Анализи вода", True), ("I4 Анализи почва", False)):
                rid = db.fetch_val("INSERT INTO registers (name, standard, mode, restricted, date_column) "
                                   "VALUES (%s, 'ifs', 'sync', %s, 'Датум') RETURNING id", (name, restricted))
                sid = db.fetch_val("""INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title)
                                      VALUES (%s, %s, %s, %s) RETURNING id""", (rid, f"f{rid}", name, f"Таб {rid}"))
                db.execute("""INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells,
                                  occurred_on) VALUES (%s, %s, %s, 7, '[]', DATE '2027-02-01')""", (rid, sid, f"Таб {rid}"))
        db.close_conn()
    page = admin_client.get("/laboratory/").get_data(as_text=True)
    assert page.count(", ред 7") == 2                       # двата регистри I4, не само првиот
    _as_user(admin_client, "rev-lab@ilios.mk", "auditor")
    page = admin_client.get("/laboratory/").get_data(as_text=True)
    assert page.count(", ред 7") == 1 and "I4 Анализи вода" not in page and "1 ограничени регистри" in page


# ------------------------------------------------------------------ PDF
def test_pdf_tall_cells_are_cut_not_500(admin_client, app, fake_google):
    aid = int(_plan(admin_client, kind="recall_test", area="Тест").headers["Location"].rstrip("/").split("/")[-1])
    desc = "Следливоста на суровината не е докажана во рок. " * 60          # ~2 900 знаци
    post(admin_client, f"/audits/{aid}/findings", {"description": desc, "classification": "minor"}, page=f"/audits/{aid}")
    r = admin_client.get(f"/audits/{aid}/report.pdf")
    assert r.status_code == 200 and r.data.startswith(b"%PDF-")
    from app import laboratory as L
    d = P.Doc("Лабораториски анализи", None, landscape=True)
    line = [1, "Вода", ("Бунар број 3, северна парцела, " * 60)[:900], "01.02.2026", "", "Лаб", "", "pH", "7", "", "", "",
            "", "", "да"]
    d.table(L.EXPORT_HEAD, [line], widths=(10, 20, 26, 18, 18, 24, 18, 22, 16, 13, 12, 12, 30, 20, 18), size=7)
    assert d.bytes().startswith(b"%PDF-")


def test_pdf_missing_glyphs_and_nb_alias():
    d = P.Doc("Т " * 80, None)
    d.table(["А"], [["≤ 5 ℃ ✓ 😀 вредност {nb}"]])
    assert d.missing_glyphs and d.clean("😀") == "?" and d.clean("{nb}") == "{nb}"
    assert d.bytes().startswith(b"%PDF-")


def test_register_pdf_row_cap(admin_client, app):
    with app.app_context():
        with db.tx():
            rid = db.fetch_val("INSERT INTO registers (name, standard, mode) VALUES ('Голем регистар', 'ifs', 'sync') "
                               "RETURNING id")
            sid = db.fetch_val("INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title) "
                               "VALUES (%s, 'fbig', 'Голем', 'Т') RETURNING id", (rid,))
            db.execute("""INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells)
                          SELECT %s, %s, 'Т', g, '[]' FROM generate_series(1, 2001) g""", (rid, sid))
        db.close_conn()
    r = admin_client.get(f"/registers/{rid}/export.pdf")
    assert r.status_code == 302
    assert "ограничен на 2000" in admin_client.get(r.headers["Location"]).get_data(as_text=True)
