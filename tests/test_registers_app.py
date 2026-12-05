"""ФАЗА 10: регистри во апликацијата (префрлање од Excel, внес, измена, поништување, документи)."""
from __future__ import annotations

import hashlib
import io

import psycopg
import pytest
from openpyxl import load_workbook

from app import audits, db
from app import registers as R
from tests.conftest import post
from tests.fakes import xlsx_bytes
from tests.test_documents import _as_user
from tests.test_registers import (  # noqa: F401 (фикстура)
    CHECK,
    _register,
    _source,
    _sql,
    _sync,
    checklist,
)

COLS = ["Датум", "Простор", "Состојба", "Затворено"]


def _hygiene(client, ids):
    reg = _register(client, "Хигиена", closed_column="Затворено")
    _source(client, reg, ids["f05"], "Чек-листа")
    assert _sync(client).status_code == 302
    return reg


def _move(client, reg, cols=COLS, kinds=None, confirm=True, **extra):
    data = {"col": cols, "note": "Договорено со QM", **extra}
    if confirm:
        data["confirm"] = "yes"
    for i, k in enumerate(kinds or [], start=1):
        data[f"kind_{i}"] = k
    data.setdefault("req_1", "on")
    return post(client, f"/registers/{reg}/move", data, page=f"/registers/{reg}/move", follow_redirects=True)


def _moved(client, ids):
    reg = _hygiene(client, ids)
    r = _move(client, reg, kinds=["date", "text", "text", "date"])
    assert "префрлен во апликацијата: 4 записи" in r.get_data(as_text=True)
    return reg


def _add(client, reg, values, **kw):
    data = {f"c{i}": v for i, v in enumerate(values, start=1)}
    return post(client, f"/registers/{reg}/records/new", data, page=f"/registers/{reg}/records/new", **kw)


def _rows(app, reg):
    return _sql(app, "SELECT * FROM register_records WHERE register_id = %s ORDER BY entry_no", reg)


# ------------------------------------------------------------------ префрлање
def test_move_register_into_app(admin_client, app, checklist):  # noqa: F811
    google, ids = checklist
    reg = _hygiene(admin_client, ids)
    page = admin_client.get(f"/registers/{reg}").get_data(as_text=True)
    assert "Префрли во апликацијата" in page and "Нов запис" not in page
    preview = admin_client.get(f"/registers/{reg}/move").get_data(as_text=True)
    for name in COLS:
        assert f'name="col" value="{name}"' in preview
    assert '<option value="date" selected>Датум</option>' in preview       # „Датум“ и „Затворено“ се датуми
    r = _move(admin_client, reg, confirm=False)
    assert "Потврдете дека ги прегледавте колоните" in r.get_data(as_text=True)
    assert _sql(app, "SELECT mode FROM registers WHERE id = %s", reg)[0]["mode"] == "sync"

    r = _move(admin_client, reg, kinds=["date", "text", "text", "date"])
    assert "префрлен во апликацијата: 4 записи" in r.get_data(as_text=True)
    assert _sql(app, "SELECT mode FROM registers WHERE id = %s", reg)[0]["mode"] == "app"
    cols = _sql(app, "SELECT name, kind, required FROM register_columns WHERE register_id = %s ORDER BY position", reg)
    assert [(c["name"], c["kind"], c["required"]) for c in cols] == [
        ("Датум", "date", True), ("Простор", "text", False), ("Состојба", "text", False), ("Затворено", "date", False)]
    rows = _rows(app, reg)
    assert [(r["entry_no"], dict(r["cells"]).get("Простор")) for r in rows] == [
        (1, "Магацин"), (2, "Ладилник"), (3, "Пакување"), (4, "Ходник")]   # по датум, без датум на крај
    f = _sql(app, "SELECT * FROM register_move_files WHERE register_id = %s", reg)
    assert len(f) == 1 and f[0]["sha256"] == hashlib.sha256(google.blobs[ids["f05"]]).hexdigest()
    assert _sql(app, "SELECT count(*) AS n FROM audit_log WHERE action = 'register.moved'")[0]["n"] == 1
    page = admin_client.get(f"/registers/{reg}").get_data(as_text=True)
    assert "Во апликацијата" in page and "Нов запис" in page and "Префрли во апликацијата" not in page
    assert admin_client.get(f"/registers/{reg}/move-files/{f[0]['source_id']}").data == google.blobs[ids["f05"]]

    # Drive повеќе не се чита: нов ред во Excel не влегува, а постоечките не се бришат.
    google.blobs[ids["f05"]] = xlsx_bytes(CHECK + [["01.12.2026", "Нов во Excel", "Во ред", ""]], title="Чек-листа")
    _sync(admin_client)
    assert len(_rows(app, reg)) == 4


def test_move_is_stopped_before_any_data_is_lost(admin_client, app, checklist):  # noqa: F811
    google, ids = checklist
    reg = _hygiene(admin_client, ids)
    # Excel е изменет по прегледот (нова колона со податоци): префрлањето се запира.
    changed = [CHECK[0], COLS + ["Забелешка"]] + [row + ["проверено"] if len(row) == 4 else row for row in CHECK[2:]]
    google.blobs[ids["f05"]] = xlsx_bytes(changed, title="Чек-листа")
    r = _move(admin_client, reg)
    assert "изменета по прегледот" in r.get_data(as_text=True)
    # Табот го нема: синхронизацијата не може да прочита, па ништо не се префрла.
    google.blobs[ids["f05"]] = xlsx_bytes(CHECK, title="Друг таб")
    r = _move(admin_client, reg, cols=COLS + ["Забелешка"])
    assert "Префрлањето е запрено" in r.get_data(as_text=True)
    assert _sql(app, "SELECT mode FROM registers WHERE id = %s", reg)[0]["mode"] == "sync"
    assert _sql(app, "SELECT count(*) AS n FROM register_columns")[0]["n"] == 0


# ------------------------------------------------------------------ записи
def test_add_edit_void_and_documents(admin_client, app, checklist):  # noqa: F811
    _google, ids = checklist
    reg = _moved(admin_client, ids)
    form = admin_client.get(f"/registers/{reg}/records/new").get_data(as_text=True)
    assert 'type="date" id="c1" name="c1" value="" required' in form
    r = _add(admin_client, reg, ["", "Кујна"], follow_redirects=True)
    assert "„Датум“ е задолжително." in r.get_data(as_text=True)
    r = _add(admin_client, reg, ["31.02.2026", "Кујна"], follow_redirects=True)
    assert "„Датум“: внесете датум." in r.get_data(as_text=True)
    r = _add(admin_client, reg, ["2026-12-04", "Кујна", "Во ред"])
    assert r.status_code == 302
    rec = _rows(app, reg)[-1]
    assert rec["entry_no"] == 5 and rec["source_id"] is None and rec["created_by"] is not None
    assert rec["cells"] == [["Датум", "04.12.2026"], ["Простор", "Кујна"], ["Состојба", "Во ред"]]
    assert str(rec["occurred_on"]) == "2026-12-04" and rec["closed_value"] is None
    page = admin_client.get(f"/registers/{reg}").get_data(as_text=True)
    assert "Кујна" in page and f'/registers/{reg}/records/{rec["id"]}' in page

    edit = admin_client.get(f"/registers/{reg}/records/{rec['id']}/edit").get_data(as_text=True)
    assert 'value="2026-12-04"' in edit
    url = f"/registers/{reg}/records/{rec['id']}/edit"
    r = post(admin_client, url, {"c1": "2026-12-04", "c2": "Кујна", "c3": "Во ред"}, page=url, follow_redirects=True)
    assert "Нема промена." in r.get_data(as_text=True)
    r = post(admin_client, url, {"c1": "2026-12-04", "c2": "Кујна", "c3": "Отворено", "c4": "2026-12-05"},
             page=url, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Записот бр. 5 е изменет." in html and "Затворено: —" in html and "Состојба: Во ред" in html
    rec = _rows(app, reg)[-1]
    assert rec["closed_value"] == "05.12.2026" and rec["updated_by"] is not None

    page = f"/registers/{reg}/records/{rec['id']}"
    r = post(admin_client, f"{page}/void", {"reason": ""}, page=page, follow_redirects=True)
    assert "Наведете причина за поништување." in r.get_data(as_text=True)
    r = post(admin_client, f"{page}/void", {"reason": "Внесен двапати"}, page=page, follow_redirects=True)
    assert "Поништен запис:</strong> Внесен двапати" in r.get_data(as_text=True)
    r = post(admin_client, url, {"c1": "2026-12-04", "c2": "Друго"}, page=page, follow_redirects=True)
    assert "поништен и не се менува" in r.get_data(as_text=True)
    assert "Кујна" not in admin_client.get(f"/registers/{reg}?hide_voided=1").get_data(as_text=True)

    pdf = admin_client.get(f"{page}.pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    ws = load_workbook(io.BytesIO(admin_client.get(f"/registers/{reg}/export.xlsx").data)).active
    head = [c.value for c in ws[1]]
    assert head[:5] == ["Бр.", "Потекло", "Датум на настанување", "Затворен период", "Поништен"]
    last = next([c.value for c in row] for row in ws.iter_rows(min_row=2) if row[0].value == 5)
    assert last[1] == "Апликација" and last[4] == "Да: Внесен двапати"
    actions = [a["action"] for a in _sql(app, "SELECT action FROM audit_log WHERE entity_type = 'register_record' "
                                              "ORDER BY id")]
    assert actions == ["register.record_added", "register.record_edited", "register.record_voided",
                       "register.record_exported"]


def test_closed_period_stays_locked_after_the_move(admin_client, app, checklist):  # noqa: F811
    _google, ids = checklist
    reg = _hygiene(admin_client, ids)
    r = post(admin_client, "/registers/archive/close", {"standard": "ifs", "year": "2025", "confirm": "yes"},
             page="/registers/archive")
    assert r.status_code == 302
    locked = [x for x in _sql(app, "SELECT * FROM register_records WHERE register_id = %s", reg) if x["period_id"]]
    assert len(locked) == 1                     # затворената ставка од 2025; отворената останува пренесена
    _move(admin_client, reg, kinds=["date", "text", "text", "date"])
    rows = {r["id"]: r for r in _rows(app, reg)}
    assert rows[locked[0]["id"]]["entry_no"] == 1 and rows[locked[0]["id"]]["period_id"] == locked[0]["period_id"]
    url = f"/registers/{reg}/records/{locked[0]['id']}/edit"
    r = post(admin_client, url, {"c1": "2025-02-03", "c2": "Промена"}, page=f"/registers/{reg}", follow_redirects=True)
    assert "е заклучен" in r.get_data(as_text=True)
    r = _add(admin_client, reg, ["2025-06-01", "Доцна ставка"], follow_redirects=True)
    assert "во затворениот период 2025" in r.get_data(as_text=True)


# ------------------------------------------------------------------ нов регистар само во апликацијата
def test_new_register_in_app_with_columns(admin_client, app):
    r = post(admin_client, "/registers/new", {"name": "Регистар за набавки", "standard": "ifs", "mode": "app",
                                              "date_column": "Датум на налог"}, page="/registers/new")
    reg = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert "уште нема колони" in admin_client.get(f"/registers/{reg}").get_data(as_text=True)
    page = f"/registers/{reg}"
    for col in ({"name": "Датум на налог", "kind": "date", "required": "on"}, {"name": "Добавувач", "kind": "text"},
                {"name": "Итност", "kind": "choice", "choices": "За веднаш\nРедовно"}, {"name": "Износ", "kind": "number"}):
        assert post(admin_client, f"/registers/{reg}/columns", col, page=page).status_code == 302
    r = post(admin_client, f"/registers/{reg}/columns", {"name": "Статус", "kind": "choice", "choices": "Само една"},
             page=page, follow_redirects=True)
    assert "барем две вредности" in r.get_data(as_text=True)
    r = _add(admin_client, reg, ["2026-12-05", "Агро Лаб", "За веднаш", "12x"], follow_redirects=True)
    assert "„Износ“: внесете број" in r.get_data(as_text=True)
    assert _add(admin_client, reg, ["2026-12-05", "Агро Лаб", "За веднаш", "1.250,50"]).status_code == 200
    assert _add(admin_client, reg, ["2026-12-05", "Агро Лаб", "За веднаш", "1250,50"]).status_code == 302
    rec = _rows(app, reg)[0]
    assert rec["entry_no"] == 1 and dict(rec["cells"])["Итност"] == "За веднаш"
    form = admin_client.get(f"/registers/{reg}/records/new").get_data(as_text=True)
    assert '<option value="За веднаш">' in form and 'inputmode="decimal"' in form
    # Постоечки регистар од Drive не станува „во апликацијата“ преку формата.
    other = _register(admin_client, "Друг")
    r = post(admin_client, f"/registers/{other}/edit", {"name": "Друг", "standard": "ifs", "mode": "app",
                                                         "date_column": "Датум"}, page=f"/registers/{other}/edit")
    assert "Префрли во апликацијата" in r.get_data(as_text=True)


def test_permissions_for_records(admin_client, app, checklist):  # noqa: F811
    _google, ids = checklist
    reg = _moved(admin_client, ids)
    rec = _rows(app, reg)[0]
    _as_user(admin_client, "operator-reg@ilios.mk", "operator")
    assert _add(admin_client, reg, ["2026-12-04", "Магацин 2"]).status_code == 302      # операторот внесува
    assert admin_client.get(f"/registers/{reg}/records/{rec['id']}/edit").status_code == 403
    assert post(admin_client, f"/registers/{reg}/records/{rec['id']}/void", {"reason": "x"},
                page=f"/registers/{reg}").status_code == 403
    assert admin_client.get(f"/registers/{reg}/move").status_code == 403
    assert admin_client.get(f"/registers/{reg}/records/{rec['id']}.pdf").status_code == 200


# ------------------------------------------------------------------ правила во базата и другите модули
def test_database_rules_for_app_registers(admin_client, app, checklist):  # noqa: F811
    _google, ids = checklist
    reg = _moved(admin_client, ids)
    rec = _rows(app, reg)[0]
    with db.connect(app.config["DATABASE_URL"]) as conn:
        for sql, params in (
            ("DELETE FROM register_records WHERE id = %s", (rec["id"],)),
            ("UPDATE registers SET mode = 'sync' WHERE id = %s", (reg,)),
            ("UPDATE register_records SET entry_no = 99 WHERE id = %s", (rec["id"],)),
            ("UPDATE register_records SET source_id = NULL WHERE id = %s", (rec["id"],)),
            ("UPDATE register_moves SET rows_moved = 0 WHERE register_id = %s", (reg,)),
            ("DELETE FROM register_columns WHERE register_id = %s", (reg,)),
        ):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute(sql, params)
        conn.execute("UPDATE register_records SET voided_by = (SELECT min(id) FROM users), voided_at = now(), "
                     "void_reason = 'x' WHERE id = %s", (rec["id"],))
        with pytest.raises(psycopg.errors.RaiseException):          # поништениот запис не се менува
            conn.execute("UPDATE register_records SET cells = '[]' WHERE id = %s", (rec["id"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO register_records (register_id, cells) VALUES (%s, '[]')", (reg,))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO register_records (register_id, cells, entry_no, created_by, created_at) "
                         "VALUES (%s, '[]', 1, 1, now())", (reg,))


def test_other_modules_see_app_records(admin_client, app, checklist):  # noqa: F811
    _google, ids = checklist
    reg = _moved(admin_client, ids)
    _add(admin_client, reg, ["2026-12-04", "Кујна", "Отворено"])
    with app.app_context():
        try:
            open_rows = audits.open_rows([reg])
            refs = [R.ref(x) for x in open_rows]
        finally:
            db.close_conn()
    assert "запис бр. 5" in refs                                   # отворена ставка внесена во апликацијата
    assert any("Чек-листа / ред" in x and "запис бр. 2" in x for x in refs)
