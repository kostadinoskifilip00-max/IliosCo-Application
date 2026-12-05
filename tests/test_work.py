"""ФАЗА 10: „+ Задача“: налог за набавки, обука, интерна ревизија, задача од мастер-планот."""
from __future__ import annotations

import datetime as dt
import io

import psycopg
import pytest

from app import db, mail, timefmt
from tests.conftest import post
from tests.test_documents import _as_user
from tests.test_registers import _sql
from tests.test_registers_app import _rows


def _app_register(client, name, date_col, cols):
    r = post(client, "/registers/new", {"name": name, "standard": "ifs", "mode": "app", "date_column": date_col},
             page="/registers/new")
    reg = int(r.headers["Location"].rstrip("/").split("/")[-1])
    for c in cols:
        assert post(client, f"/registers/{reg}/columns", c, page=f"/registers/{reg}").status_code == 302
    return reg


def _po_register(client):
    return _app_register(client, "Регистар за набавки", "Датум на налог", [
        {"name": "Датум на налог", "kind": "date", "required": "on"},
        {"name": "Добавувач", "kind": "text", "required": "on"},
        {"name": "Производ", "kind": "text"},
        {"name": "Количина", "kind": "number"}])


def _settings(client, **regs):
    data = {k: str(v) for k, v in regs.items()}
    return post(client, "/work/settings", data, page="/work/settings", follow_redirects=True)


def _new(client, kind, data, files=None, **kw):
    payload = dict(data)
    if files:
        payload["files"] = [(io.BytesIO(content), name) for name, content in files]
    return post(client, f"/work/new/{kind}", payload, page=f"/work/new/{kind}", **kw)


def _items(app):
    return _sql(app, "SELECT * FROM work_items ORDER BY id")


def _admin_id(app):
    return _sql(app, "SELECT min(id) AS id FROM users")[0]["id"]


def test_purchase_order_writes_register_row_and_document(admin_client, app):
    reg = _po_register(admin_client)
    assert "уште не е поставен" in admin_client.get("/work/new").get_data(as_text=True)
    html = _settings(admin_client, purchase_order=reg).get_data(as_text=True)
    assert "додадени колони Број, Итност, Статус" in html
    cols = [c["name"] for c in _sql(app, "SELECT name FROM register_columns WHERE register_id = %s ORDER BY position", reg)]
    assert cols == ["Датум на налог", "Добавувач", "Производ", "Количина", "Број", "Итност", "Статус"]
    assert _sql(app, "SELECT status_column FROM registers WHERE id = %s", reg)[0]["status_column"] == "Статус"

    today = timefmt.today()
    form = admin_client.get("/work/new/purchase_order?urgency=urgent").get_data(as_text=True)
    assert 'name="c2"' in form and 'name="c5"' not in form          # „Број“ го пополнува апликацијата
    assert f'value="{today.isoformat()}"' in form
    r = _new(admin_client, "purchase_order", {"urgency": "urgent", "c1": today.isoformat(), "c2": "Агро Лаб ДООЕЛ",
                                              "c3": "Ѓубриво", "c4": "12,5", "note": "Итно за сеидба"},
             files=[("ponuda.pdf", b"%PDF-1.4 ponuda"), ("faktura.pdf", b"%PDF-1.4 faktura")])
    assert r.status_code == 302
    item = _items(app)[0]
    no = f"НН-{today.year}-0001"
    assert (item["public_no"], item["urgency"], item["status"], item["due_on"]) == (no, "urgent", "open", today)
    assert item["assignee_id"] == _admin_id(app) and item["record_id"] is not None
    rec = _rows(app, reg)[0]
    vals = dict(rec["cells"])
    assert (vals["Број"], vals["Итност"], vals["Статус"], vals["Добавувач"]) == (no, "За веднаш", "Отворена",
                                                                               "Агро Лаб ДООЕЛ")
    page = admin_client.get(f"/work/{item['id']}").get_data(as_text=True)
    assert f"Налог за набавка бр. {no}" in page and "ponuda.pdf" in page and "faktura.pdf" in page
    pdf = admin_client.get(f"/work/{item['id']}.pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    f = _sql(app, "SELECT id FROM work_item_files WHERE work_item_id = %s ORDER BY id", item["id"])[0]
    assert admin_client.get(f"/work/{item['id']}/files/{f['id']}").data == b"%PDF-1.4 ponuda"

    _new(admin_client, "purchase_order", {"urgency": "regular", "due_on": (today + dt.timedelta(days=10)).isoformat(),
                                          "c1": today.isoformat(), "c2": "Семе Плус"})
    assert _items(app)[1]["public_no"] == f"НН-{today.year}-0002"

    url = f"/work/{item['id']}"
    assert post(admin_client, f"{url}/status", {"status": "in_progress"}, page=url).status_code == 302
    assert dict(_rows(app, reg)[0]["cells"])["Статус"] == "Во тек"
    r = post(admin_client, f"{url}/status", {"status": "postponed"}, page=url, follow_redirects=True)
    assert "Наведете причина." in r.get_data(as_text=True)
    later = today + dt.timedelta(days=3)
    post(admin_client, f"{url}/status", {"status": "postponed", "note": "Добавувачот доцни",
                                         "due_on": later.isoformat()}, page=url)
    item = _items(app)[0]
    assert (item["status"], item["due_on"], item["status_note"]) == ("postponed", later, "Добавувачот доцни")
    post(admin_client, f"{url}/status", {"status": "closed", "note": "Примено"}, page=url)
    assert _items(app)[0]["status"] == "closed" and dict(_rows(app, reg)[0]["cells"])["Статус"] == "Затворена"
    r = post(admin_client, f"{url}/status", {"status": "open"}, page=url, follow_redirects=True)
    assert "затворена или откажана" in r.get_data(as_text=True)
    actions = [a["action"] for a in _sql(app, "SELECT action FROM audit_log WHERE entity_type = 'work_item' "
                                              "AND entity_id = %s ORDER BY id", str(item["id"]))]
    assert actions == ["work.created", "work.exported", "work.status", "work.status", "work.status"]


def test_training_needs_a_document_and_audit_creates_followups(admin_client, app):
    today = timefmt.today()
    tr = _app_register(admin_client, "Регистар за обуки", "Датум на обука", [
        {"name": "Датум на обука", "kind": "date", "required": "on"}, {"name": "Тема", "kind": "text"},
        {"name": "Категорија", "kind": "choice", "choices": "Хигиена\nHACCP"}])
    ia = _app_register(admin_client, "Регистар за интерни ревизии", "Датум", [
        {"name": "Датум", "kind": "date", "required": "on"}, {"name": "Подрачје", "kind": "text"}])
    _settings(admin_client, training=tr, internal_audit=ia)

    assert _new(admin_client, "training", {"urgency": "regular", "due_on": today.isoformat(), "c1": today.isoformat(),
                                           "c2": "Лична хигиена", "c3": "Хигиена"}).status_code == 302
    item = _items(app)[0]
    url = f"/work/{item['id']}"
    assert "Недостасува документ" in admin_client.get(url).get_data(as_text=True)
    r = post(admin_client, f"{url}/status", {"status": "closed"}, page=url, follow_redirects=True)
    assert "Прикачете барем еден документ" in r.get_data(as_text=True)
    assert "без документ" in admin_client.get("/").get_data(as_text=True)
    assert "Лична хигиена" in admin_client.get("/work/?tab=missing").get_data(as_text=True)
    r = post(admin_client, f"{url}/files", {"files": [(io.BytesIO(b"lista"), "prisutni.pdf"),
                                                      (io.BytesIO(b"test"), "test.pdf")]}, page=url)
    assert r.status_code == 302
    post(admin_client, f"{url}/status", {"status": "closed"}, page=url)
    assert _items(app)[0]["status"] == "closed"

    me = _admin_id(app)
    r = _new(admin_client, "internal_audit", {"urgency": "regular", "due_on": today.isoformat(),
                                              "c1": today.isoformat(), "c2": "Магацин",
                                              "next_title_1": "Корективна мерка за етикети", "next_user_1": str(me)},
             follow_redirects=True)
    assert "внесете рок" in r.get_data(as_text=True)
    r = _new(admin_client, "internal_audit", {"urgency": "regular", "due_on": today.isoformat(),
                                              "c1": today.isoformat(), "c2": "Магацин",
                                              "next_title_1": "Корективна мерка за етикети", "next_user_1": str(me),
                                              "next_due_1": (today + dt.timedelta(days=5)).isoformat()},
             files=[("izvestaj.pdf", b"%PDF izvestaj")])
    assert r.status_code == 302
    audit_item, child = _items(app)[1], _items(app)[2]
    assert audit_item["public_no"] == f"ИР-{today.year}-0001"
    assert (child["public_no"], child["parent_id"], child["kind"], child["assignee_id"]) == (
        f"ЗД-{today.year}-0001", audit_item["id"], "task", me)
    page = admin_client.get(f"/work/{audit_item['id']}").get_data(as_text=True)
    assert "Следни чекори" in page and "Корективна мерка за етикети" in page


def test_task_from_master_plan_and_validation(admin_client, app):
    today = timefmt.today()
    me = _admin_id(app)
    with app.app_context():
        with db.tx():
            did = db.fetch_val("""INSERT INTO activity_definitions (standard, source, source_ref, code, title, periodicity,
                                      responsible_user_id, is_active, confirmed_by)
                                  VALUES ('ifs', 'tab', 'Мапа#5', 'К-07', 'Калибрација на ваги', 'event', %s, true, %s)
                                  RETURNING id""", (me, me))
        db.close_conn()
    r = _new(admin_client, "task", {"urgency": "regular"}, follow_redirects=True)
    assert "Внесете рок." in r.get_data(as_text=True)
    r = _new(admin_client, "task", {"urgency": "regular", "due_on": (today - dt.timedelta(days=1)).isoformat(),
                                    "title": "x"}, follow_redirects=True)
    assert "во минатото" in r.get_data(as_text=True)
    r = _new(admin_client, "task", {"urgency": "urgent"}, follow_redirects=True)
    assert "внесете назив" in r.get_data(as_text=True)
    assert _new(admin_client, "task", {"urgency": "urgent", "definition": str(did)}).status_code == 302
    item = _items(app)[0]
    assert (item["title"], item["definition_id"], item["assignee_id"], item["due_on"]) == (
        "К-07 Калибрација на ваги", did, me, today)
    assert "К-07 Калибрација на ваги" in admin_client.get("/work/?tab=urgent").get_data(as_text=True)
    # Без поставен регистар налогот за набавки не може да се отвори.
    r = _new(admin_client, "purchase_order", {"urgency": "regular", "due_on": today.isoformat()},
             follow_redirects=True)
    assert "не е поставен" in r.get_data(as_text=True)


def test_upload_above_two_megabytes_is_accepted(admin_client, app):
    today = timefmt.today()
    tr = _app_register(admin_client, "Обуки", "Датум", [{"name": "Датум", "kind": "date", "required": "on"}])
    _settings(admin_client, training=tr)
    big = b"%PDF" + b"0" * (3 * 1024 * 1024)                  # 3 MB: повеќе од општото ограничување од 2 MB
    r = _new(admin_client, "training", {"urgency": "regular", "due_on": today.isoformat(), "c1": today.isoformat()},
             files=[("skeniran-spisok.pdf", big)])
    assert r.status_code == 302
    assert _sql(app, "SELECT size_bytes FROM stored_files ORDER BY size_bytes DESC LIMIT 1")[0]["size_bytes"] == len(big)


def test_permissions_and_digest(admin_client, app):
    today = timefmt.today()
    reg = _po_register(admin_client)
    _settings(admin_client, purchase_order=reg)
    _new(admin_client, "purchase_order", {"urgency": "urgent", "c1": today.isoformat(), "c2": "Агро"})
    me = _admin_id(app)
    with app.app_context():
        try:
            rows = mail._digest(me, today)
        finally:
            db.close_conn()
    assert any(r["code"] == f"НН-{today.year}-0001" and r["title"].endswith("(За веднаш)") for r in rows)
    _as_user(admin_client, "operator-work@ilios.mk", "operator")
    assert admin_client.get("/work/settings").status_code == 403
    assert _new(admin_client, "purchase_order", {"urgency": "regular", "due_on": today.isoformat(),
                                                 "c1": today.isoformat(), "c2": "Семе"}).status_code == 302
    item = _items(app)[1]
    url = f"/work/{item['id']}"
    assert post(admin_client, f"{url}/status", {"status": "in_progress"}, page=url).status_code == 302
    assert "+ Задача" in admin_client.get("/").get_data(as_text=True)


def test_database_rules_for_tasks(admin_client, app):
    today = timefmt.today()
    _new(admin_client, "task", {"urgency": "regular", "due_on": today.isoformat(), "title": "Проверка"},
         files=[("a.pdf", b"a")])
    item = _items(app)[0]
    with db.connect(app.config["DATABASE_URL"]) as conn:
        for sql in ("DELETE FROM work_items WHERE id = %s", "UPDATE work_items SET public_no = 'X' WHERE id = %s",
                    "DELETE FROM work_item_files WHERE work_item_id = %s",
                    "UPDATE work_item_files SET file_name = 'b' WHERE work_item_id = %s"):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute(sql, (item["id"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE work_items SET status = 'postponed', status_note = NULL WHERE id = %s", (item["id"],))
        conn.execute("UPDATE work_items SET status = 'closed', closed_by = created_by, closed_at = now() WHERE id = %s",
                     (item["id"],))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE work_items SET title = 'Друго' WHERE id = %s", (item["id"],))
