"""Две Master Mapping табели: IFS Food v8 и GlobalG.A.P. (симулиран Drive)."""
from __future__ import annotations

import io

from openpyxl import load_workbook

from app import db
from tests.conftest import post
from tests.fakes import GSHEET, PDF


def _add_gg_mapping(google, ids) -> None:
    gg_folder = google.files[ids["gg01"]]["parents"][0]
    ids["gg02"] = google.add("GG-PR-02 Наводнување.pdf", PDF, gg_folder, md5Checksum="kkk111", size="7000")
    ids["gg_mm"] = google.add("GG листа на документи", GSHEET, gg_folder)
    link = {"v": "отвори", "links": [f"https://drive.google.com/file/d/{ids['gg02']}/view"]}
    google.sheets[ids["gg_mm"]] = {"tabs": [{"title": "Мапа", "rows": [  # ист таб како кај IFS
        ["GlobalG.A.P. — листа на документи"],
        ["Р.бр.", "Шифра", "Назив на документ", "Тип", "Верзија", "Линк", "Статус"],
        ["1", "GG-PR-02", "Наводнување", "Процедура", "01", link, "Активен"],
        ["2", "PR-04", "Хигиена на берачи", "Процедура", "01", "", "Активен"],
    ]}]}


def _settings(client, ids, gg_id=""):
    return post(client, "/admin/settings", {
        "root_folder": ids["root"], "master_mapping": "", "sheet_title": "", "header_row": "",
        "gg_master_mapping": gg_id and f"https://docs.google.com/spreadsheets/d/{gg_id}/edit",
        "gg_sheet_title": "Мапа", "gg_header_row": "", "code_regex": "",
        "max_items": "20000", "max_depth": "30", "register_profile_limit": "100", "max_excel_mb": "15",
    }, page="/admin/settings")


def _run(client) -> int:
    r = post(client, "/integration/run", page="/integration/")
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def test_two_mappings_discovery_report_export_and_import(admin_client, app, fake_google):
    google, ids = fake_google
    _add_gg_mapping(google, ids)
    assert _settings(admin_client, ids, ids["gg_mm"]).status_code == 302
    run_id = _run(admin_client)
    with app.app_context():
        run = db.fetch_one("SELECT * FROM discovery_runs WHERE id = %s", (run_id,))
        assert run["status"] == "completed", run["error"]
        assert set(run["stats"]["mappings"]) == {"ifs", "globalgap"}
        assert run["stats"]["mapping"]["file_id"] == ids["mm"]  # IFS останува главната (стари извештаи)
        by_src = {r["source"]: r["n"] for r in db.fetch_all(
            "SELECT source, count(*) AS n FROM discovery_mapping_rows WHERE run_id = %s GROUP BY source", (run_id,))}
        assert by_src == {"ifs": 11, "globalgap": 2}
        gg3 = db.fetch_one("SELECT * FROM discovery_mapping_rows WHERE run_id = %s AND source = 'globalgap' "
                           "AND row_number = 3", (run_id,))
        assert gg3["match_status"] == "link" and gg3["matched_drive_file_id"] == ids["gg02"]
        titles = [f["title"] for f in db.fetch_all(
            "SELECT title FROM discovery_findings WHERE run_id = %s", (run_id,))]
    assert "Ист код во IFS и GlobalG.A.P. Master Mapping: PR-04" in titles
    # дупликатот во IFS останува во IFS, не се меша со GlobalG.A.P.
    assert "Ист код во повеќе редови на Master Mapping: PR-01" in titles
    assert not any(t.startswith("Ист код во повеќе редови на Master Mapping (GlobalG.A.P.)") for t in titles)

    page = admin_client.get(f"/integration/runs/{run_id}").get_data(as_text=True)
    assert "GG листа на документи" in page and "<h3>GlobalG.A.P.</h3>" in page
    rows_page = admin_client.get(f"/integration/runs/{run_id}/mapping?source=globalgap").get_data(as_text=True)
    assert "GG-PR-02" in rows_page and "PR-01" not in rows_page
    wb = load_workbook(io.BytesIO(admin_client.get(f"/integration/runs/{run_id}/export.xlsx").data))
    ws = wb["Master Mapping"]
    assert ws.cell(1, 1).value == "Извор"
    assert {ws.cell(r, 1).value for r in range(2, ws.max_row + 1)} == {"IFS Food v8", "GlobalG.A.P."}

    r = post(admin_client, f"/integration/runs/{run_id}/approve", {"note": "ок", "confirm": "yes"},
             page=f"/integration/runs/{run_id}")
    assert r.status_code == 302
    r = post(admin_client, "/documents/import", {"row": ["globalgap:Мапа#3"]}, page="/documents/import")
    assert r.status_code == 302
    with app.app_context():
        doc = db.fetch_one("SELECT * FROM documents WHERE original_code = 'GG-PR-02'")
        assert doc["standard"] == "globalgap"  # редот нема колона „стандард“: важи изворот
        entry = db.fetch_one("SELECT * FROM master_mapping_entries WHERE document_id = %s", (doc["id"],))
        assert (entry["source"], entry["sheet_title"], entry["sheet_row"]) == ("globalgap", "Мапа", 3)


def test_same_file_for_both_mappings_is_refused(admin_client, app, fake_google):
    _google, ids = fake_google
    r = post(admin_client, "/admin/settings", {
        "root_folder": ids["root"], "master_mapping": ids["mm"], "gg_master_mapping": ids["mm"],
        "max_items": "20000", "max_depth": "30", "register_profile_limit": "100", "max_excel_mb": "15",
    }, page="/admin/settings")
    assert r.status_code == 200 and "не смее да биде истата табела" in r.get_data(as_text=True)
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM settings WHERE key = 'drive.gg_mapping_file_id'") == 0
