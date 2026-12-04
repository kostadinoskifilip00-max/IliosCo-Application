"""ФАЗА 7: интерни проверки — чек-листа од P&Cs, план, одговори, наоди, преглед на CAPA."""
from __future__ import annotations

import psycopg
import pytest

from app import audits as AU
from app import db
from tests.conftest import post
from tests.fakes import XLSX, xlsx_bytes
from tests.test_documents import _as_user
from tests.test_registers import CHECK, _register, _source, _sync

HEAD = ["x", "SGUID", "SSGUID", "Column2", "PIGUID", "ifna", "RelatedPQ", "PIGUID&NO", "NA Exempt",
        "Odeljak", "Opis/Princip", "Kriterijum", "Nivo", "DA", "NE"]
PCS = [HEAD,
       [None, "s1", None, "1", None, None, None, "NO", None, "FV 01 INTERNAL DOCUMENTATION", "-"],
       [None, None, None, "0", "p1", "NA", "#N/A", "p1NO", "False", "FV-Smart 01.01", "Процедура за документи",
        "Документите се контролирани", "Minor Must", "x"],
       [None, None, None, "0", "p2", "NA", "#N/A", "p2NO", "False", "FV-Smart 01.02", "#REF!", "Записите се чуваат",
        "Major Must"],
       [None, "s2", None, "1", None, None, None, "NO", None, "FV 02 IMPROVEMENT", "-"],
       [None, None, None, "0", "p3", "NA", "#N/A", "p3NO", "False", "FV-Smart 02.01", "План за подобрување",
        "Постои план", "Minor Must"]]


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def test_parse_pcs_sections_errors_and_escaped_tab_name():
    title, items = AU.parse_pcs(xlsx_bytes(PCS, title=" P&amp;Cs"))   # така е насловот во GRASP датотеката
    assert title == " P&amp;Cs" and [i["code"] for i in items] == ["FV-Smart 01.01", "FV-Smart 01.02", "FV-Smart 02.01"]
    assert [i["section"] for i in items] == ["FV 01 INTERNAL DOCUMENTATION"] * 2 + ["FV 02 IMPROVEMENT"]
    assert items[1]["problem"] == "Грешка во ќелија: #REF!" and items[0]["problem"] is None   # #N/A во помошна колона не е проблем
    with pytest.raises(AU.Err):
        AU.parse_pcs(xlsx_bytes([["a", "b"]], title="P&Cs"))
    items = AU.parse_manual("## Документација\nДали постои процедура?\n\nДали е одобрена?")
    assert [(i["section"], i["requirement"]) for i in items] == [("Документација", "Дали постои процедура?"),
                                                                ("Документација", "Дали е одобрена?")]


def _checklist(client, google, ids):
    fid_ = google.add("Интерна проверка Глобал ГАП 2026.xlsx", XLSX, ids["root"])
    google.blobs[fid_] = xlsx_bytes(PCS, title="P&Cs")
    r = post(client, "/audits/checklists", {"name": "GG 2026", "standard": "globalgap", "source": "xlsx", "drive": fid_},
             page="/audits/checklists")
    assert r.status_code == 302, r.get_data(as_text=True)
    cid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert "1 прашања имаат проблем" in client.get(f"/audits/checklists/{cid}").get_data(as_text=True)
    assert post(client, f"/audits/checklists/{cid}/approve", page=f"/audits/checklists/{cid}").status_code == 302
    return cid


def _plan(client, **kw):
    data = {"year": "2026", "month": "3", "kind": "internal_audit", "standard": "globalgap", "area": "Оранжерии",
            "auditor": "1", **kw}
    r = post(client, "/audits/plan", data, page="/audits/")
    assert r.status_code == 302
    return r


def test_audit_flow_findings_and_lock(admin_client, app, fake_google):
    google, ids = fake_google
    cid = _checklist(admin_client, google, ids)
    with app.app_context():
        db.execute("INSERT INTO responsibilities (user_id, area) VALUES (1, 'оранжерии и магацин')")
        db.close_conn()
    # Интерна проверка без чек-листа не се планира; тест за отповикување може.
    assert "/audits/" in _plan(admin_client).headers["Location"]
    assert _sql(app, "SELECT count(*) AS n FROM audits")[0]["n"] == 0
    loc = _plan(admin_client, checklist=str(cid)).headers["Location"]
    aid = int(loc.rstrip("/").split("/")[-1])
    a = _sql(app, "SELECT * FROM audits WHERE id = %s", aid)[0]
    assert "одговорен за областа" in a["independence_warning"]             # предупредување, не забрана (одговор 5)
    items = _sql(app, "SELECT id FROM audit_checklist_items WHERE checklist_id = %s ORDER BY seq", cid)
    i1, i2, i3 = (i["id"] for i in items)
    page = f"/audits/{aid}"
    # „Неусогласено“ без класификација: ништо не се зачувува.
    post(admin_client, f"/audits/{aid}/answers", {f"r{i1}": "C", f"r{i2}": "NC", f"n{i2}": "Нема записи"}, page=page)
    assert _sql(app, "SELECT count(*) AS n FROM audit_answers")[0]["n"] == 0
    post(admin_client, f"/audits/{aid}/answers", {f"r{i1}": "C", f"r{i2}": "NC", f"n{i2}": "Нема записи",
                                                  f"c{i2}": "major"}, page=page)
    f = _sql(app, "SELECT * FROM audit_findings")
    assert len(f) == 1 and f[0]["public_id"] == f"IA-2026-{aid:03d}-01" and f[0]["classification"] == "major"
    # Неодговорено прашање: проверката не се завршува.
    post(admin_client, f"/audits/{aid}/complete", {"summary": "Добро"}, page=page)
    assert _sql(app, "SELECT status FROM audits WHERE id = %s", aid)[0]["status"] == "in_progress"
    post(admin_client, f"/audits/{aid}/answers", {f"r{i3}": "NA"}, page=page)
    post(admin_client, f"/audits/{aid}/complete", {"summary": "Еден наод"}, page=page)
    assert _sql(app, "SELECT status FROM audits WHERE id = %s", aid)[0]["status"] == "completed"
    post(admin_client, f"/audits/{aid}/answers", {f"r{i1}": "NA"}, page=page)
    assert _sql(app, "SELECT result FROM audit_answers WHERE item_id = %s", i1)[0]["result"] == "C"
    with app.app_context(), pytest.raises(psycopg.errors.RaiseException):
        db.execute("UPDATE audit_answers SET result = 'NA' WHERE item_id = %s", (i1,))
    assert "data-print" in admin_client.get(f"/audits/{aid}/report").get_data(as_text=True)


def test_finding_closes_with_final_document_and_management_approval(admin_client, app, fake_google):
    """Ф7 (02.12.2026): финален потпишан документ од QM, затворањето го одобрува раководството."""
    import io

    from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, login
    loc = _plan(admin_client, kind="recall_test", area="Тест за отповикување").headers["Location"]
    aid = int(loc.rstrip("/").split("/")[-1])
    post(admin_client, f"/audits/{aid}/findings", {"description": "Следливоста трае 6 часа", "classification": "minor"},
         page=f"/audits/{aid}")
    fid_ = _sql(app, "SELECT id, public_id FROM audit_findings")[0]
    assert fid_["public_id"].startswith("RT-2026-")
    url = f"/audits/findings/{fid_['id']}"
    post(admin_client, f"{url}/close", {"comment": "Ефективно", "document_url": "https://drive.google.com/x"},
         page=url)                                                         # без број во регистарот
    post(admin_client, url, {"nc_ref": "NCR-2026-014", "responsible": "Магацин"}, page=url)
    post(admin_client, f"{url}/close", {"comment": "Ефективно"}, page=url)  # без документ
    assert _sql(app, "SELECT close_submitted_at FROM audit_findings")[0]["close_submitted_at"] is None
    _as_user(admin_client, "odd@ilios.mk", "department_responsible")      # може да уредува, не може да поднесе
    assert post(admin_client, f"{url}/close", {"comment": "ok"}, page=url).status_code == 403
    post(admin_client, "/logout")
    login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _as_user(admin_client, "qm@ilios.mk", "quality_manager")
    r = post(admin_client, f"{url}/close", {"comment": "Проверено по 30 дена: тестот трае 2 часа",
                                            "document_file": (io.BytesIO(b"%PDF-1.4 potpishan"), "zapisnik.pdf")},
             page=url)
    assert r.status_code == 302
    row = _sql(app, "SELECT status, close_document_sha256, close_submitted_by FROM audit_findings")[0]
    assert row["status"] == "open" and row["close_document_sha256"]
    assert post(admin_client, url, {"nc_ref": "друг"}, page=url).status_code == 302      # по поднесување: не се менува
    assert _sql(app, "SELECT nc_ref FROM audit_findings")[0]["nc_ref"] == "NCR-2026-014"
    assert post(admin_client, f"{url}/decide", {"decision": "approve"}, page=url).status_code == 403   # QM не одобрува
    post(admin_client, "/logout")
    login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _as_user(admin_client, "uprava@ilios.mk", "management")
    post(admin_client, f"{url}/decide", {"decision": "return"}, page=url)                   # враќање бара причина
    assert _sql(app, "SELECT close_submitted_at FROM audit_findings")[0]["close_submitted_at"] is not None
    post(admin_client, f"{url}/decide", {"decision": "approve", "note": "Одобрено"}, page=url)
    row = _sql(app, "SELECT status, nc_ref, closed_by, close_submitted_by FROM audit_findings")[0]
    assert row["status"] == "closed" and row["nc_ref"] == "NCR-2026-014" and row["closed_by"] != row["close_submitted_by"]
    assert admin_client.get(f"{url}/document").data == b"%PDF-1.4 potpishan"
    actions = [r["action"] for r in _sql(app, "SELECT action FROM audit_log WHERE action LIKE 'audit.finding_clos%%'")]
    assert actions == ["audit.finding_close_submitted", "audit.finding_closed"]
    with app.app_context(), pytest.raises(psycopg.errors.RaiseException):
        db.execute("UPDATE audit_findings SET nc_ref = 'x'")
    with app.app_context(), pytest.raises(psycopg.errors.RaiseException):
        db.execute("DELETE FROM audits")


def test_submitter_cannot_approve_own_closure(admin_client, app, fake_google):
    loc = _plan(admin_client, kind="recall_test", area="Тест").headers["Location"]
    aid = int(loc.rstrip("/").split("/")[-1])
    post(admin_client, f"/audits/{aid}/findings", {"description": "x", "classification": "minor"}, page=f"/audits/{aid}")
    f = _sql(app, "SELECT id FROM audit_findings")[0]
    url = f"/audits/findings/{f['id']}"
    post(admin_client, url, {"nc_ref": "NCR-1"}, page=url)
    post(admin_client, f"{url}/close", {"comment": "ок", "document_url": "https://drive.google.com/d"}, page=url)
    post(admin_client, f"{url}/decide", {"decision": "approve"}, page=url)    # администраторот и поднел и одобрува
    assert _sql(app, "SELECT status FROM audit_findings")[0]["status"] == "open"


def test_capa_overview_shows_open_rows_and_hides_restricted(admin_client, app, fake_google):
    google, ids = fake_google
    google.blobs[ids["f05"]] = xlsx_bytes(CHECK, title="Чек-листа")
    reg = _register(admin_client, "I5 Неусогласености", closed_column="Затворено")
    _source(admin_client, reg, ids["f05"], "Чек-листа")
    hidden = _register(admin_client, "Здравствени книшки", restricted="on")
    _sync(admin_client)
    post(admin_client, "/audits/capa", {"register": [str(reg), str(hidden)]}, page="/audits/capa")
    page = admin_client.get("/audits/capa").get_data(as_text=True)
    assert "Ладилник" in page and "Магацин" not in page            # само отворените (без датум на затворање)
    _as_user(admin_client, "mgmt@ilios.mk", "management")
    page = admin_client.get("/audits/capa").get_data(as_text=True)
    assert "I5 Неусогласености" in page and "Здравствени книшки" not in page
    assert post(admin_client, "/audits/capa", {"register": []}, page="/audits/capa").status_code == 403
    assert _sql(app, "SELECT count(*) AS n FROM registers WHERE capa_view")[0]["n"] == 2
