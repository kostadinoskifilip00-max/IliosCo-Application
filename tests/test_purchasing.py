"""ФАЗА 5А: набавки, прием и добавувачи — само читање од синхронизираните регистри."""
from __future__ import annotations

import datetime as dt

import psycopg
import pytest

from app import db, timefmt
from tests.conftest import post
from tests.test_documents import _as_user, _doc, _import, _run, _with_content


def _days(n: int) -> str:
    return (timefmt.today() + dt.timedelta(days=n)).strftime("%d.%m.%Y")


def _reg(app, name: str, rows: dict[str, list[list[tuple[str, str]]]]) -> int:
    """Регистар со редови по таб, без Drive (како по синхронизација)."""
    with app.app_context():
        try:
            with db.tx():
                rid = db.fetch_val("INSERT INTO registers (name, standard, mode) VALUES (%s, 'ifs', 'sync') RETURNING id",
                                   (name,))
                for tab, recs in rows.items():
                    sid = db.fetch_val("INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title) "
                                       "VALUES (%s, %s, %s, %s) RETURNING id", (rid, f"f{rid}{tab}", name, tab))
                    for i, cells in enumerate(recs, start=2):
                        db.execute("INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells) "
                                   "VALUES (%s, %s, %s, %s, %s)", (rid, sid, tab, i, db.jsonb([list(c) for c in cells])))
            return rid
        finally:
            db.close_conn()


def _setup(client, app) -> dict:
    i1 = _reg(app, "I1 Набавки", {"производство": [
        [("датум", _days(-20)), ("Добавувач", "Агро „Плус“ ДООЕЛ"), ("Датум на прием", "")],      # без прием
        [("датум", _days(-20)), ("Добавувач", "Агро Плус ДООЕЛ"), ("Датум на прием", _days(-18))],
        [("датум", _days(-3)), ("Добавувач", "Семе Ко"), ("Датум на прием", "")],                  # уште во рок
        [("датум", _days(-30)), ("Добавувач", "Непознат ДОО"), ("Датум на прием", "")],
    ]})
    i2 = _reg(app, "I2 Прием", {"прием на роба": [
        [("Датум на прием", _days(-18)), ("Доставувач", "Агро Плус ДООЕЛ"), ("Одлука за прием", "Прифатено")],
        [("Датум на прием", _days(-5)), ("Доставувач", "Семе-Ко"), ("Одлука за прием", "Одбиено")],
        [("Датум на прием", _days(-4)), ("Доставувач", "Непознат ДОО"), ("Одлука за прием", "Условно прифатено")],
    ]})
    prof = _reg(app, "I3 Профил", {
        "Supplier_Profile": [
            [("Добавувач", "Агро Плус ДООЕЛ"), ("Статус", "Одобрен"), ("Сертификати", "GlobalG.A.P."),
             ("Рок на важност", _days(30))],
            [("Добавувач", "Семе Ко"), ("Статус", "Условно"), ("Рок на важност", _days(-1))],
        ]})
    i3 = _reg(app, "I3 Добавувачи", {
        "Suppliers_OCENA": [
            [("Датум", _days(-400)), ("Добавувач", "Агро Плус ДООЕЛ"), ("Вкупно", "82"), ("Следна оценка", _days(-35))],
            [("Датум", _days(-40)), ("Добавувач", "Агро Плус ДООЕЛ"), ("Вкупно", "90"), ("Следна оценка", _days(325))],
            [("Датум", _days(-500)), ("Добавувач", "Семе Ко"), ("Вкупно", "60"), ("Следна оценка", _days(-10))],
        ],
    })
    r = post(client, "/purchasing/registers", {"purchases": i1, "receipts": i2, "suppliers": i3, "profiles": prof}, page="/purchasing/")
    assert r.status_code == 302
    return {"i1": i1, "i2": i2, "i3": i3}


def test_report_links_purchases_receipts_and_suppliers(admin_client, app):
    _setup(admin_client, app)
    with app.test_request_context(), app.app_context():
        from app import purchasing as P

        rep = P.report()
        db.close_conn()
    # Набавка постара од 7 дена без прием; онаа од пред 3 дена е уште во рок.
    assert sorted(r["supplier"] for r in rep["no_receipt"]) == ["Агро „Плус“ ДООЕЛ", "Непознат ДОО"]
    # „Одбиено“ и „Условно прифатено“ не се прифатени.
    assert sorted(r["decision"] for r in rep["not_accepted"]) == ["Одбиено", "Условно прифатено"]
    # Нормализација: наводници и цртички не прават нов добавувач; „Непознат ДОО“ го нема во I3.
    assert [u["name"] for u in rep["unknown"]] == ["Непознат ДОО"]
    assert dict(rep["by_status"]) == {"Одобрен": 1, "Условно": 1, "нема во I3": 1}


def test_alias_resolves_supplier_and_is_audited(admin_client, app):
    _setup(admin_client, app)
    r = post(admin_client, "/purchasing/aliases", {"alias": "Непознат ДОО", "supplier": "Семе Ко"}, page="/purchasing/")
    assert r.status_code == 302
    page = admin_client.get("/purchasing/").get_data(as_text=True)
    assert "Добавувачи во I1/I2 што ги нема во I3" in page
    with app.test_request_context(), app.app_context():
        from app import purchasing as P

        assert P.report()["unknown"] == []
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'supplier_alias.added'") == 1
        aid = db.fetch_val("SELECT id FROM supplier_aliases")
        db.close_conn()
    assert post(admin_client, f"/purchasing/aliases/{aid}/remove", page="/purchasing/").status_code == 302
    r = post(admin_client, "/purchasing/aliases", {"alias": "x", "supplier": ""}, page="/purchasing/")
    assert r.status_code == 302  # празен добавувач: порака, без запис


def test_suppliers_reminders(admin_client, app):
    _setup(admin_client, app)
    with app.test_request_context(), app.app_context():
        from app import purchasing as P

        s = P.suppliers()
        db.close_conn()
    agro, seme = s["агро плус дооел"], s["семе ко"]
    assert agro["cert_soon"] and not agro["cert_expired"] and not agro["eval_overdue"]   # 30 дена < 60
    assert agro["next_eval"] == timefmt.today() + dt.timedelta(days=325)                 # од последната оценка
    assert seme["cert_expired"] and seme["eval_overdue"]
    page = admin_client.get("/purchasing/suppliers").get_data(as_text=True)
    assert "истекува наскоро" in page and "истечен" in page and "задоцнета" in page


def test_form_card_saved_edited_audited_not_deleted(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-01")
    r = post(admin_client, "/purchasing/forms", {"document": doc["public_id"], "filled_by": "Магационер",
                                                 "approved_by": "QA"}, page="/purchasing/forms")
    assert r.status_code == 302
    edit = admin_client.get(f"/purchasing/forms?doc={doc['id']}").get_data(as_text=True)
    assert "Магационер" in edit                      # измената тргнува од постојните вредности
    post(admin_client, "/purchasing/forms", {"document": doc["public_id"], "filled_by": "Магационер",
                                            "approved_by": "Менаџмент"}, page="/purchasing/forms")
    with app.app_context():
        assert db.fetch_val("SELECT approved_by FROM form_cards") == "Менаџмент"
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'form_card.saved'") == 2
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute("DELETE FROM form_cards")
        db.close_conn()
    r = post(admin_client, "/purchasing/forms", {"document": "НЕМА-999"}, page="/purchasing/forms")
    assert "не е пронајден" in r.get_data(as_text=True)


def test_operator_cannot_change_purchasing(admin_client, app):
    _setup(admin_client, app)
    _as_user(admin_client, "op@ilios.mk", "operator")
    assert admin_client.get("/purchasing/").status_code == 403
    assert post(admin_client, "/purchasing/aliases", {"alias": "a", "supplier": "b"}, page="/").status_code == 403
