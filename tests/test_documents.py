"""ФАЗА 2: контрола на документи, Master Mapping и Архива А (со симулиран Drive)."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import re

import psycopg
import pytest
from openpyxl import load_workbook

from app import db, timefmt
from app import doccontrol as D
from tests.conftest import login, post, set_root
from tests.fakes import DOCX, PDF, XLSX

_CHECKED = re.compile(r'name="row" value="([^"]+)"[^>]*\bchecked\b')
_ROW = re.compile(r'name="row" value="([^"]+)"')


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plus_year(d: dt.date) -> dt.date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:                      # 29 февруари
        return d.replace(year=d.year + 1, day=28)


def _with_content(google, ids) -> None:
    """Содржина за бинарните датотеки што се преземаат (PDF/DOCX/XLSX)."""
    google.blobs[ids["pr01"]] = b"PR-01 docx, verzija 02"
    google.blobs[ids["pr02"]] = b"%PDF-1.4 PR-02 verzija 01"
    google.blobs[ids["pr03"]] = b"PR-03 docx"
    google.blobs[ids["pr04"]] = b"PR-04 docx, verzija 03"
    google.blobs[ids["gg01"]] = b"%PDF-1.4 GG-PR-01 verzija 01"


def _run(client, ids, approve=True) -> int:
    set_root(client, ids["root"])
    r = post(client, "/integration/run", page="/integration/")
    run_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
    if approve:
        r = post(client, f"/integration/runs/{run_id}/approve", {"note": "Прегледано со QM", "confirm": "yes"},
                 page=f"/integration/runs/{run_id}")
        assert r.status_code == 302
    return run_id


def _import(client, keys=None, **kw):
    page = client.get("/documents/import").get_data(as_text=True)
    if keys is None:
        keys = _CHECKED.findall(page)
    return post(client, "/documents/import", {"row": keys}, page="/documents/import", **kw)


def _doc(app, code):
    with app.app_context():
        return db.fetch_one("SELECT * FROM documents WHERE original_code = %s", (code,))


def _versions(app, doc_id):
    with app.app_context():
        rows = db.fetch_all("SELECT * FROM document_versions WHERE document_id = %s ORDER BY id", (doc_id,))
        for v in rows:
            v["files"] = db.fetch_all("SELECT * FROM document_files WHERE document_version_id = %s ORDER BY id",
                                      (v["id"],))
        return rows


def _new_version(client, doc_id, drive_id, label, change_type="content"):
    return post(client, f"/documents/{doc_id}/versions",
                {"drive": f"https://drive.google.com/file/d/{drive_id}/view?usp=sharing", "version_label": label,
                 "change_type": change_type, "summary": "Ажурирање по интерна проверка"},
                page=f"/documents/{doc_id}", follow_redirects=True)


def _submit_and_approve(client, doc_id, version_id):
    r = post(client, f"/documents/versions/{version_id}/submit", page=f"/documents/{doc_id}")
    assert r.status_code == 302
    return post(client, f"/documents/versions/{version_id}/approve", {"confirm": "yes"},
                page=f"/documents/{doc_id}", follow_redirects=True)


# ---------------------------------------------------------------- преземање
def test_import_needs_an_approved_discovery(admin_client, app, fake_google):
    _g, ids = fake_google
    page = admin_client.get("/documents/import").get_data(as_text=True)
    assert "Прво потврдете го интеграцискиот извештај" in page
    run_id = _run(admin_client, ids, approve=False)
    assert "Прво потврдете го интеграцискиот извештај" in admin_client.get("/documents/import").get_data(as_text=True)
    post(admin_client, "/documents/import", {"row": ["ifs:Мапа#3"]}, page="/documents/")
    with app.test_request_context():
        with pytest.raises(D.DocError, match="потврден интеграциски извештај"):
            D.import_rows(run_id, ["ifs:Мапа#3"], None)
        assert db.fetch_val("SELECT count(*) FROM documents") == 0
    assert "потврден</strong> интеграциски извештај" in admin_client.get("/documents/").get_data(as_text=True)


def test_import_preselects_reliable_rows_and_creates_documents(admin_client, app, fake_google):
    _g, ids = fake_google
    run_id = _run(admin_client, ids)
    page = admin_client.get("/documents/import").get_data(as_text=True)
    # линк или код: однапред избрани; по назив: избор на корисникот; останатите не може да се изберат
    assert sorted(_CHECKED.findall(page)) == sorted(f"ifs:Мапа#{n}" for n in (3, 4, 6, 7, 8))
    assert sorted(_ROW.findall(page)) == sorted(f"ifs:Мапа#{n}" for n in (3, 4, 5, 6, 7, 8, 9))
    for label in ("Неактивен во Master Mapping", "Нема сигурна датотека", "Назив"):
        assert label in page

    r = _import(admin_client)
    assert r.status_code == 302 and r.headers["Location"].endswith("/documents/")
    today = timefmt.today()
    with app.app_context():
        docs = db.fetch_all("SELECT * FROM documents ORDER BY id")
        assert [d["public_id"] for d in docs] == [f"ILS-D-{i:06d}" for i in range(1, 6)]
        assert [d["original_code"] for d in docs] == ["PR-01", "PR-02", "PR-04", "GG-PR-01", "F-05"]
        assert {d["original_code"]: d["standard"] for d in docs}["GG-PR-01"] == "globalgap"
        v = db.fetch_one("SELECT * FROM document_versions WHERE document_id = %s", (docs[0]["id"],))
        assert (v["status"], v["version_label"], v["change_type"]) == ("active", "02", "initial")
        assert v["effective_from"] == today and v["review_due"] == _plus_year(today)
        f = db.fetch_one("SELECT * FROM document_files WHERE document_version_id = %s", (v["id"],))
        assert f["drive_file_id"] == ids["pr01"] and f["md5"] == "aaa111" and f["frozen_at"] is None
        assert f["drive_modified_at"] is not None and "Процедури" in f["path_snapshot"]
        src = db.fetch_one("SELECT * FROM master_mapping_entries WHERE document_id = %s", (docs[0]["id"],))
        assert (src["discovery_run_id"], src["sheet_title"], src["sheet_row"], src["match_status"]) == \
            (run_id, "Мапа", 3, "link")
        assert db.fetch_val("SELECT count(*) FROM v_master_mapping") == 5
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'document.imported'") == 5

    index = admin_client.get("/documents/").get_data(as_text=True)
    assert "Контрола на документи" in index and "ILS-D-000001" in index and "Без копија 5" in index
    detail = admin_client.get(f"/documents/{docs[0]['id']}").get_data(as_text=True)
    assert "Master Mapping, Мапа ред 3" in detail and "Нема зачувана копија." in detail

    # повторно: преземените редови не може да се изберат, а ништо не се дуплира
    page = admin_client.get("/documents/import").get_data(as_text=True)
    assert _CHECKED.findall(page) == [] and page.count('<span class="badge plain">Веќе преземено</span>') == 5
    r = _import(admin_client, keys=["ifs:Мапа#3", "ifs:Мапа#4"], follow_redirects=True)
    assert "Не е избран ниту еден ред што може да се преземе." in r.get_data(as_text=True)
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM documents") == 5


def test_import_keeps_one_row_per_code_and_per_file(admin_client, app, fake_google):
    google, ids = fake_google
    rows = google.sheets[ids["mm"]]["tabs"][1]["rows"]

    def link(file_id):
        return {"v": "отвори", "links": [f"https://drive.google.com/file/d/{file_id}/view"]}

    rows.insert(-1, ["12", "PR-02", "Прием на суровини (втор ред)", "Процедура", "IFS", "01", link(ids["pr02"]),
                     "Активен"])
    rows.insert(-1, ["13", "PR-78", "Друг код, иста датотека", "Процедура", "IFS", "01", link(ids["pr04"]),
                     "Активен"])
    run_id = _run(admin_client, ids)
    with app.test_request_context():
        cands = {c["row_number"]: c for c in D.import_candidates(run_id)}
    # редот со линк е посигурен од редот поврзан само по код
    assert (cands[14]["state"], cands[14]["preselect"]) == ("ready", True)
    assert cands[4]["state"] == "duplicate_row"
    assert (cands[15]["state"], cands[15]["preselect"]) == ("ready", True)
    assert cands[6]["state"] == "duplicate_file"
    page = admin_client.get("/documents/import").get_data(as_text=True)
    assert "Кодот се повторува во Master Mapping" in page and "Датотеката е во друг ред или документ" in page


# ---------------------------------------------------------------- верзии и копии
def test_new_version_in_new_file_supersedes_and_keeps_both_copies(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-01")
    new_id = google.add("PR-01 Контрола на документи в03.docx", DOCX, None, md5Checksum="abc303")
    google.blobs[new_id] = b"PR-01 docx, verzija 03"

    r = _new_version(admin_client, doc["id"], new_id, "03", "replacement")
    html = r.get_data(as_text=True)
    assert "Новата верзија е додадена како нацрт." in html and "Зачувана е копија" not in html
    draft = _versions(app, doc["id"])[-1]
    assert (draft["status"], draft["version_label"], draft["change_type"]) == ("draft", "03", "replacement")
    # втора отворена верзија не е дозволена
    r = _new_version(admin_client, doc["id"], new_id, "04")
    assert "Верзија 03 е веќе во подготовка." in r.get_data(as_text=True)

    post(admin_client, f"/documents/versions/{draft['id']}/submit", page=f"/documents/{doc['id']}")
    r = post(admin_client, f"/documents/versions/{draft['id']}/approve", {}, page=f"/documents/{doc['id']}",
             follow_redirects=True)
    assert "Потврдете дека ја прегледавте верзијата" in r.get_data(as_text=True)
    r = post(admin_client, f"/documents/versions/{draft['id']}/approve", {"confirm": "yes"},
             page=f"/documents/{doc['id']}", follow_redirects=True)
    assert "Верзијата е одобрена и е во сила. Верзија 02 е заменета и е во Архива А." in r.get_data(as_text=True)
    # второ кликнување (на пр. од друг прелистувач): ништо не се менува
    r = post(admin_client, f"/documents/versions/{draft['id']}/approve", {"confirm": "yes"},
             page=f"/documents/{doc['id']}", follow_redirects=True)
    assert "Верзијата е во статус „Во сила“, па ова не е можно." in r.get_data(as_text=True)

    old, new = _versions(app, doc["id"])
    today = timefmt.today()
    assert (old["status"], old["effective_to"]) == ("superseded", today)
    assert (new["status"], new["effective_from"], new["review_due"]) == ("active", today, _plus_year(today))
    assert new["files"][0]["frozen_source_sha256"] == _sha(b"PR-01 docx, verzija 03")
    # заменетата верзија беше во друга датотека, неизменета: копијата се зема и по замената
    old_sha = old["files"][0]["frozen_source_sha256"]
    assert old_sha == _sha(b"PR-01 docx, verzija 02") and old["files"][0]["frozen_pdf_sha256"] is None

    archive = admin_client.get("/documents/archive").get_data(as_text=True)
    assert "PR-01" in archive and "Заменета" in archive and old_sha in archive
    r = admin_client.get(f"/documents/files/{old_sha}?name=PR-01 верзија 02")
    assert r.status_code == 200 and r.data == b"PR-01 docx, verzija 02"
    assert r.mimetype == DOCX and "PR-01%20" in r.headers["Content-Disposition"]
    assert r.headers["Content-Disposition"].endswith(".docx")
    mm = admin_client.get("/documents/master-mapping").get_data(as_text=True)
    assert "PR-01" in mm and ">03<" in mm and ">02<" not in mm
    with app.app_context():
        actions = [a["action"] for a in db.fetch_all(
            "SELECT action FROM audit_log WHERE action LIKE 'document.%%' AND action <> 'document.imported' ORDER BY id")]
    assert actions == ["document.version_created", "document.version_submitted", "document.version_activated",
                       "document.frozen", "document.frozen"]


def test_same_file_new_version_saves_the_copy_before_editing(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-02")
    r = _new_version(admin_client, doc["id"], ids["pr02"], "02")
    assert "Зачувана е копија од верзија 01 пред да се уредува истата датотека." in r.get_data(as_text=True)
    v01 = _versions(app, doc["id"])[0]
    assert v01["files"][0]["frozen_pdf_sha256"] == _sha(b"%PDF-1.4 PR-02 verzija 01")

    # авторот ја уредува истата датотека во Drive
    google.files[ids["pr02"]].update(md5Checksum="bbb2v2", modifiedTime="2026-12-01T08:00:00.000Z")
    google.blobs[ids["pr02"]] = b"%PDF-1.4 PR-02 verzija 02"
    draft = _versions(app, doc["id"])[1]
    r = _submit_and_approve(admin_client, doc["id"], draft["id"])
    assert "Копијата не е зачувана" not in r.get_data(as_text=True)
    old, new = _versions(app, doc["id"])
    assert old["status"] == "superseded"
    assert old["files"][0]["frozen_pdf_sha256"] == _sha(b"%PDF-1.4 PR-02 verzija 01")
    assert new["files"][0]["frozen_pdf_sha256"] == _sha(b"%PDF-1.4 PR-02 verzija 02")
    assert new["files"][0]["md5"] == "bbb2v2"


def test_copy_is_refused_when_the_file_was_already_edited(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "GG-PR-01")
    # датотеката е изменета пред копијата да се зачува
    google.files[ids["gg01"]].update(md5Checksum="ggg7v2")
    google.blobs[ids["gg01"]] = b"%PDF-1.4 GG-PR-01 verzija 02"
    r = _new_version(admin_client, doc["id"], ids["gg01"], "02")
    html = r.get_data(as_text=True)
    assert "Копија од верзија 01 не е зачувана." in html
    assert "Истата датотека во Drive е веќе изменета за верзија 02" in html

    # ниту масовното зачувување не ја снима новата содржина како верзија 01
    r = post(admin_client, "/documents/freeze-pending", page="/documents/?tab=unfrozen", follow_redirects=True)
    assert "Зачувани копии: 4. Без копија уште: 1, од кои 1 со грешка." in r.get_data(as_text=True)
    v01 = _versions(app, doc["id"])[0]
    assert v01["files"][0]["frozen_at"] is None and "верзија 02" in v01["files"][0]["freeze_error"]

    draft = _versions(app, doc["id"])[1]
    r = _submit_and_approve(admin_client, doc["id"], draft["id"])
    assert "Копијата не е зачувана." in r.get_data(as_text=True)
    old, new = _versions(app, doc["id"])
    assert old["status"] == "superseded" and old["files"][0]["frozen_at"] is None
    assert new["files"][0]["frozen_pdf_sha256"] == _sha(b"%PDF-1.4 GG-PR-01 verzija 02")
    archive = admin_client.get("/documents/archive?q=GG-PR").get_data(as_text=True)
    assert "GG-PR-01" in archive and "Нема" in archive


def test_google_files_are_exported_as_pdf_and_original_format(admin_client, app, fake_google):
    google, ids = fake_google
    google.blobs[f"{ids['evid']}:{PDF}"] = b"%PDF-1.4 evidencija"
    google.blobs[f"{ids['evid']}:{XLSX}"] = b"PK evidencija xlsx"
    _run(admin_client, ids)
    _import(admin_client, keys=["ifs:Мапа#9"])
    with app.app_context():
        doc = db.fetch_one("SELECT * FROM documents")
    assert doc["original_code"] is None and doc["title"] == "Евиденција на прием 2025"
    v = _versions(app, doc["id"])[0]
    r = post(admin_client, f"/documents/versions/{v['id']}/freeze", page=f"/documents/{doc['id']}",
             follow_redirects=True)
    assert "Копијата е зачувана." in r.get_data(as_text=True)
    f = _versions(app, doc["id"])[0]["files"][0]
    assert f["frozen_pdf_sha256"] == _sha(b"%PDF-1.4 evidencija")
    assert f["frozen_source_sha256"] == _sha(b"PK evidencija xlsx")
    r = admin_client.get(f"/documents/files/{f['frozen_source_sha256']}")
    assert r.data == b"PK evidencija xlsx" and r.headers["Content-Disposition"].endswith(".xlsx")


def test_freeze_pending_reports_errors(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    del google.blobs[ids["pr04"]]
    _run(admin_client, ids)
    _import(admin_client)
    r = post(admin_client, "/documents/freeze-pending", page="/documents/?tab=unfrozen", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Зачувани копии: 4. Без копија уште: 1, од кои 1 со грешка." in html
    assert "PR-04 Хигиена v2.docx" in html
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM stored_files") == 4
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'document.frozen'") == 4
    unfrozen = admin_client.get("/documents/?tab=unfrozen").get_data(as_text=True)
    assert "PR-04" in unfrozen and "PR-01" not in unfrozen


# ---------------------------------------------------------------- враќање, откажување, повлекување
def test_return_cancel_and_withdraw(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-04")
    new_id = google.add("PR-04 Хигиена v4.docx", DOCX, None, md5Checksum="ddd4v4")
    google.blobs[new_id] = b"PR-04 v4"
    _new_version(admin_client, doc["id"], new_id, "04")
    draft = _versions(app, doc["id"])[1]
    post(admin_client, f"/documents/versions/{draft['id']}/submit", page=f"/documents/{doc['id']}")
    r = post(admin_client, f"/documents/versions/{draft['id']}/return", {"comment": ""},
             page=f"/documents/{doc['id']}", follow_redirects=True)
    assert "Напишете што треба да се смени." in r.get_data(as_text=True)
    r = post(admin_client, f"/documents/versions/{draft['id']}/return", {"comment": "Додадете ја новата зона"},
             page=f"/documents/{doc['id']}", follow_redirects=True)
    assert "Вратена со коментар: Додадете ја новата зона" in r.get_data(as_text=True)
    # повлекување не е дозволено додека верзија чека одобрување
    post(admin_client, f"/documents/versions/{draft['id']}/submit", page=f"/documents/{doc['id']}")
    r = post(admin_client, f"/documents/{doc['id']}/withdraw", {"reason": "Споена со PR-01"},
             page=f"/documents/{doc['id']}", follow_redirects=True)
    assert "Една верзија чека одобрување." in r.get_data(as_text=True)
    post(admin_client, f"/documents/versions/{draft['id']}/return", {"comment": "Не е потребна"},
         page=f"/documents/{doc['id']}")
    r = post(admin_client, f"/documents/versions/{draft['id']}/cancel", page=f"/documents/{doc['id']}",
             follow_redirects=True)
    assert "Нацртот е откажан." in r.get_data(as_text=True)

    r = post(admin_client, f"/documents/{doc['id']}/withdraw", {"reason": ""}, page=f"/documents/{doc['id']}",
             follow_redirects=True)
    assert "Наведете причина за повлекување." in r.get_data(as_text=True)
    r = post(admin_client, f"/documents/{doc['id']}/withdraw", {"reason": "Споена со PR-01"},
             page=f"/documents/{doc['id']}", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Документот е повлечен." in html and "Споена со PR-01" in html
    active, cancelled = _versions(app, doc["id"])
    assert (active["status"], cancelled["status"]) == ("withdrawn", "cancelled")
    assert active["effective_to"] == timefmt.today()
    # копијата е зачувана пред повлекувањето
    assert active["files"][0]["frozen_source_sha256"] == _sha(b"PR-04 docx, verzija 03")
    assert "PR-04" not in admin_client.get("/documents/master-mapping").get_data(as_text=True)
    assert "Повлечена" in admin_client.get("/documents/archive").get_data(as_text=True)
    withdrawn = admin_client.get("/documents/?tab=withdrawn").get_data(as_text=True)
    assert "PR-04" in withdrawn and "Повлечен" in withdrawn
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'document.withdrawn'") == 1


def test_manual_document_from_drive_link(admin_client, app, fake_google):
    google, ids = fake_google
    google.blobs[ids["pr03"]] = b"PR-03 docx"
    page = "/documents/new"
    form = {"code": "PR-03", "title": "Следливост", "doc_type": "Процедура", "standard": "ifs",
            "version_label": "01", "summary": ""}
    r = post(admin_client, page, {**form, "title": ""}, page=page)
    assert "Внесете назив на документот." in r.get_data(as_text=True)
    r = post(admin_client, page, {**form, "drive": f"https://drive.google.com/drive/folders/{ids['root']}"}, page=page)
    assert "Тоа е фолдер." in r.get_data(as_text=True)
    r = post(admin_client, page, {**form, "drive": "1NepostoeckaDatotekaVoDrive000001"}, page=page)
    assert r.status_code == 200 and "Внесете назив" not in r.get_data(as_text=True)
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM documents") == 0

    r = post(admin_client, page, {**form, "drive": f"https://drive.google.com/file/d/{ids['pr03']}/view"}, page=page)
    assert r.status_code == 302
    doc = _doc(app, "PR-03")
    v = _versions(app, doc["id"])[0]
    assert (v["status"], v["change_type"]) == ("draft", "initial")
    assert "PR-03" not in admin_client.get("/documents/master-mapping").get_data(as_text=True)
    r = post(admin_client, page, {**form, "drive": ids["pr03"]}, page=page)
    assert "Веќе постои активен документ со код PR-03." in r.get_data(as_text=True)

    r = _submit_and_approve(admin_client, doc["id"], v["id"])
    assert "Верзијата е одобрена и е во сила." in r.get_data(as_text=True)
    assert "PR-03" in admin_client.get("/documents/master-mapping").get_data(as_text=True)
    assert _versions(app, doc["id"])[0]["files"][0]["frozen_source_sha256"] == _sha(b"PR-03 docx")


# ---------------------------------------------------------------- Master Mapping и извоз
def test_master_mapping_excel_export_is_audited(admin_client, app, fake_google):
    _g, ids = fake_google
    _run(admin_client, ids)
    _import(admin_client)
    r = admin_client.get("/documents/master-mapping.xlsx")
    assert r.status_code == 200
    ws = load_workbook(io.BytesIO(r.data))["Master Mapping"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][:3] == ("Document ID", "Код", "Назив") and len(rows) == 6
    assert {row[1] for row in rows[1:]} == {"PR-01", "PR-02", "PR-04", "GG-PR-01", "F-05"}
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'master_mapping.exported'") == 1


def test_stored_file_download_only_for_known_copies(admin_client):
    assert admin_client.get("/documents/files/" + "a" * 64).status_code == 404
    assert admin_client.get("/documents/files/../../etc").status_code == 404
    assert admin_client.get("/documents/files/NOTAHASH").status_code == 404


# ---------------------------------------------------------------- дозволи
def _as_user(client, email, role, password="Smena-Lozinka-1"):
    r = post(client, "/admin/users/new", {"full_name": "Корисник Тест", "email": email, "roles": [role],
                                          "password": password}, page="/admin/users/new")
    assert r.status_code == 302
    post(client, "/logout")
    login(client, email, password)
    post(client, "/password", {"current_password": password, "new_password": "Rabota-Nova-22",
                               "new_password_repeat": "Rabota-Nova-22"}, page="/password")


def test_operator_reads_but_cannot_change_documents(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    post(admin_client, "/documents/freeze-pending", page="/documents/")
    doc = _doc(app, "PR-01")
    sha = _versions(app, doc["id"])[0]["files"][0]["frozen_source_sha256"]
    _as_user(admin_client, "operator@ilios.mk", "operator")
    c = admin_client
    assert c.get("/documents/").status_code == 200
    assert c.get(f"/documents/{doc['id']}").status_code == 200
    assert c.get(f"/documents/files/{sha}").status_code == 200
    detail = c.get(f"/documents/{doc['id']}").get_data(as_text=True)
    assert "Нова верзија" not in detail and "Повлечи документ" not in detail
    for url in ("/documents/new", "/documents/import", "/documents/master-mapping"):
        assert c.get(url).status_code == 403, url
    v = _versions(app, doc["id"])[0]
    assert post(c, f"/documents/{doc['id']}/withdraw", {"reason": "x"}, page="/documents/").status_code == 403
    assert post(c, f"/documents/versions/{v['id']}/freeze", page="/documents/").status_code == 403
    assert post(c, "/documents/freeze-pending", page="/documents/").status_code == 403


def test_document_controller_runs_the_workflow(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-02")
    _as_user(admin_client, "dokumenti@ilios.mk", "document_controller")
    new_id = google.add("PR-02 Прием на суровини в02.pdf", PDF, None, md5Checksum="bbbv02")
    google.blobs[new_id] = b"%PDF-1.4 PR-02 v02"
    _new_version(admin_client, doc["id"], new_id, "02")
    draft = _versions(app, doc["id"])[1]
    r = _submit_and_approve(admin_client, doc["id"], draft["id"])
    assert "Верзијата е одобрена и е во сила." in r.get_data(as_text=True)
    assert admin_client.get("/documents/master-mapping").status_code == 200


# ---------------------------------------------------------------- правила во базата
def test_database_keeps_history_intact(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    post(admin_client, "/documents/freeze-pending", page="/documents/")
    doc = _doc(app, "PR-01")
    v = _versions(app, doc["id"])[0]
    f = v["files"][0]
    with db.connect(app.config["DATABASE_URL"]) as conn:
        for sql, params in (
            ("DELETE FROM document_versions WHERE id = %s", (v["id"],)),
            ("DELETE FROM documents WHERE id = %s", (doc["id"],)),
            ("DELETE FROM document_files WHERE id = %s", (f["id"],)),
            ("UPDATE document_versions SET status = 'draft' WHERE id = %s", (v["id"],)),
            ("UPDATE document_versions SET version_label = 'X' WHERE id = %s", (v["id"],)),
            ("UPDATE document_files SET frozen_source_sha256 = NULL, frozen_at = NULL WHERE id = %s", (f["id"],)),
            ("UPDATE document_files SET drive_file_id = 'drugo' WHERE id = %s", (f["id"],)),
            ("UPDATE stored_files SET mime_type = 'x' WHERE sha256 = %s", (f["frozen_source_sha256"],)),
            ("DELETE FROM stored_files WHERE sha256 = %s", (f["frozen_source_sha256"],)),
        ):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute(sql, params)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO stored_files (sha256, size_bytes, mime_type, content) VALUES (%s, 3, 'x', %s)",
                         ("0" * 64, b"abc"))
        # втора верзија во сила за ист документ
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("""INSERT INTO document_versions (document_id, version_label, status, change_type,
                                approved_on, approved_by, effective_from)
                            VALUES (%s, '99', 'active', 'content', CURRENT_DATE, 1, CURRENT_DATE)""", (doc["id"],))
        # затворена верзија не се менува
        conn.execute("UPDATE document_versions SET status = 'superseded' WHERE id = %s", (v["id"],))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE document_versions SET change_summary = 'x' WHERE id = %s", (v["id"],))
        # ист код не смее да имаат два активни документи
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO documents (original_code, title) VALUES ('pr-01', 'Дупликат')")
        # најмногу една верзија во подготовка по документ
        conn.execute("INSERT INTO document_versions (document_id, version_label, change_type) "
                     "VALUES (%s, '03', 'content')", (doc["id"],))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO document_versions (document_id, version_label, change_type) "
                         "VALUES (%s, '04', 'content')", (doc["id"],))


def test_dashboard_points_to_the_next_step(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    home = admin_client.get("/").get_data(as_text=True)
    assert "Фаза 1: поврзување со Drive" in home and "Во изградба" in home
    _run(admin_client, ids)
    home = admin_client.get("/").get_data(as_text=True)
    assert "Фаза 2: контрола на документи" in home and "/documents/import" in home
    _import(admin_client)
    home = admin_client.get("/").get_data(as_text=True)
    assert "5 документи немаат зачувана копија" in home
    post(admin_client, "/documents/freeze-pending", page="/documents/")
    home = admin_client.get("/").get_data(as_text=True)
    assert "Сите документи во сила имаат зачувана копија." in home


def test_stale_page_cannot_change_a_version_twice(admin_client, app, fake_google, monkeypatch):
    google, ids = fake_google
    _with_content(google, ids)
    _run(admin_client, ids)
    _import(admin_client)
    doc = _doc(app, "PR-02")
    new_id = google.add("PR-02 в02.pdf", PDF, None, md5Checksum="bbbv02")
    google.blobs[new_id] = b"%PDF-1.4 v02"
    _new_version(admin_client, doc["id"], new_id, "02")
    draft = _versions(app, doc["id"])[1]
    _submit_and_approve(admin_client, doc["id"], draft["id"])
    # друг корисник ја одобрил меѓу читањето и запишувањето: верзијата се гледа како „на одобрување“
    real = D.get_version
    monkeypatch.setattr(D, "get_version", lambda vid: {**real(vid), "status": "in_approval"})
    with app.test_request_context(), pytest.raises(D.DocError, match="во меѓувреме сменета"):
        D.approve_version(draft["id"], None, None)
    old, new = _versions(app, doc["id"])
    assert (old["status"], new["status"]) == ("superseded", "active")
