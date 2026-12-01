"""Discovery од почеток до крај со симулиран Google Drive."""
import io

import psycopg
import pytest
from openpyxl import load_workbook

from app import db
from tests.conftest import post, set_root


def _run(admin_client, ids):
    set_root(admin_client, ids["root"])
    r = post(admin_client, "/integration/run", page="/integration/")
    assert r.status_code == 302
    run_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
    return run_id


def _findings(app, run_id):
    with app.app_context():
        return db.fetch_all("SELECT * FROM discovery_findings WHERE run_id = %s ORDER BY id", (run_id,))


def test_discovery_end_to_end(admin_client, app, fake_google):
    _google, ids = fake_google
    run_id = _run(admin_client, ids)
    with app.app_context():
        run = db.fetch_one("SELECT * FROM discovery_runs WHERE id = %s", (run_id,))
        assert run["status"] == "completed", run["error"]
        st = run["stats"]
        assert st["folders"] == 7 and st["files"] == 15 and st["shortcuts"] == 1
        assert run["master_mapping_file_id"] == ids["mm"]
        rows = {r["row_number"]: r for r in db.fetch_all(
            "SELECT * FROM discovery_mapping_rows WHERE run_id = %s", (run_id,))}
    m = {n: r["match_status"] for n, r in rows.items()}
    assert m[3] == "link" and rows[3]["matched_drive_file_id"] == ids["pr01"]
    assert m[4] == "code" and rows[4]["matched_drive_file_id"] == ids["pr02"]  # архивата е изоставена
    # PR-03 (латиница) не се совпаѓа по код со „ПР-03“ (кирилица), но се совпаѓа по назив
    assert m[5] == "title" and rows[5]["matched_drive_file_id"] == ids["pr03"]
    assert m[6] == "code" and m[7] == "code" and m[8] == "code"
    assert m[9] == "title" and rows[9]["matched_drive_file_id"] == ids["evid"]
    assert m[10] == "outside_root"
    assert m[11] == "inaccessible"
    assert m[12] == "not_found"
    assert m[13] == "ambiguous"
    assert len(rows) == 11

    f = _findings(app, run_id)
    titles = " | ".join(x["title"] for x in f)
    cats = {x["category"] for x in f}
    assert {"mapping", "unmapped_document", "mapping_without_document", "duplicate", "inconsistency",
            "needs_review", "register_form", "automation", "limitation"} <= cats
    assert "Идентична содржина: 2 датотеки" in titles
    assert "Ист код во повеќе редови на Master Mapping: PR-01" in titles
    assert "Можна неусогласеност на верзијата" in titles
    assert "кирилица и латиница" in " ".join(x["detail"] or "" for x in f)
    assert "Кодот „РR-09“ содржи и кирилични и латинични букви" in titles
    assert any(x["title"] == "Кодот од Master Mapping го нема во името на датотеката"
               and ids["pr03"] in x["drive_file_ids"] for x in f)
    assert "Master Mapping содржи 1 неактивен ред" in titles
    assert "Колоните во „Мапа“ се препознаени автоматски" in titles
    assert any(x["title"].startswith("Не може да се прочита: План за ѓубрење") for x in f)
    assert "1 кратенка (shortcuts)" in titles
    assert "Google Forms: 1" in titles
    # Excel и Google Sheets регистри се профилирани (колони и години)
    with app.app_context():
        prof = db.fetch_one("SELECT profile FROM discovery_items WHERE run_id = %s AND drive_file_id = %s",
                            (run_id, ids["f05"]))["profile"]
        assert prof["tabs"][0]["date_columns"] == ["Датум"] and prof["tabs"][0]["years_in_sample"] == [2025, 2026]
        prof2 = db.fetch_one("SELECT profile FROM discovery_items WHERE run_id = %s AND drive_file_id = %s",
                             (run_id, ids["evid"]))["profile"]
        assert prof2["tabs"][0]["headers"][0] == "Датум на прием"
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'discovery.completed'") == 1


def test_report_pages_render(admin_client, app, fake_google):
    _google, ids = fake_google
    run_id = _run(admin_client, ids)
    page = admin_client.get(f"/integration/runs/{run_id}").get_data(as_text=True)
    for heading in ("Број и вид на документи", "Структура на фолдерите", "Структура на Master Mapping",
                    "Документи без мапирање", "Записи без соодветен документ", "Потенцијални дупликати",
                    "Неусогласени кодови и називи", "Документи што бараат проверка", "Регистри и формулари",
                    "Предложени автоматизации", "Технички ограничувања", "Потврда на интеграцијата"):
        assert heading in page, heading
    assert "ILIOS Документација" in page
    files = admin_client.get(f"/integration/runs/{run_id}/files?mapped=no&kind=pdf").get_data(as_text=True)
    assert "Записник интерна контрола 01.2026.pdf" in files
    assert "PR-02 Прием на суровини.pdf</strong>" not in files  # мапирана
    mp = admin_client.get(f"/integration/runs/{run_id}/mapping?status=ambiguous").get_data(as_text=True)
    assert "Контрола на документи (дупликат ред)" in mp
    dash = admin_client.get("/").get_data(as_text=True)
    assert "Последен Discovery" in dash and "15" in dash


def test_export_xlsx_and_json(admin_client, app, fake_google):
    _google, ids = fake_google
    run_id = _run(admin_client, ids)
    r = admin_client.get(f"/integration/runs/{run_id}/export.xlsx")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.data))
    assert wb.sheetnames == ["Резиме", "Структура", "Датотеки", "Master Mapping", "Наоди", "Наоди - детали",
                             "Регистри"]
    assert wb["Датотеки"].max_row == 17  # заглавие + 15 датотеки + 1 кратенка
    assert wb["Master Mapping"].max_row == 12
    j = admin_client.get(f"/integration/runs/{run_id}/export.json").get_json()
    assert len(j["items"]) == 24 and len(j["mapping_rows"]) == 11
    with app.app_context():
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'discovery.exported'") == 2


def test_approval_locks_the_report(admin_client, app, fake_google):
    _google, ids = fake_google
    run_id = _run(admin_client, ids)
    r = post(admin_client, f"/integration/runs/{run_id}/approve", {"note": "Без потврда"},
             page=f"/integration/runs/{run_id}", follow_redirects=True)
    assert "Означете дека сте го прегледале" in r.get_data(as_text=True)
    r = post(admin_client, f"/integration/runs/{run_id}/approve", {"note": "Прегледано со QM", "confirm": "yes"},
             page=f"/integration/runs/{run_id}", follow_redirects=True)
    assert "Интеграцијата е потврдена" in r.get_data(as_text=True)
    with db.connect(app.config["DATABASE_URL"]) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE discovery_runs SET approval_note = 'x' WHERE id = %s", (run_id,))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM discovery_findings WHERE run_id = %s", (run_id,))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE discovery_items SET name = 'x' WHERE run_id = %s", (run_id,))
    assert "Интеграцијата е потврдена" in admin_client.get("/").get_data(as_text=True)


def test_missing_mapping_and_ambiguous_candidates(admin_client, app, fake_google):
    google, ids = fake_google
    # втора табела со „Master Mapping“ во името → апликацијата не избира сама
    from tests.fakes import GSHEET
    google.add("Master Mapping стара", GSHEET, ids["root"])
    run_id = _run(admin_client, ids)
    f = _findings(app, run_id)
    assert any(x["severity"] == "critical" and "кандидати за Master Mapping" in x["title"] for x in f)
    page = admin_client.get(f"/integration/runs/{run_id}").get_data(as_text=True)
    assert "критични наоди" in page


def test_root_not_shared_fails_with_clear_message(admin_client, app, fake_google):
    google, ids = fake_google
    from app.google.client import GoogleApiError
    google.errors[ids["root"]] = GoogleApiError(404, "File not found", "notFound")
    run_id = _run(admin_client, ids)
    with app.app_context():
        run = db.fetch_one("SELECT * FROM discovery_runs WHERE id = %s", (run_id,))
    assert run["status"] == "failed"
    assert "Коренскиот фолдер не може да се отвори" in run["error"]
    page = admin_client.get(f"/integration/runs/{run_id}").get_data(as_text=True)
    assert "Discovery не заврши успешно" in page


def test_item_cap_is_reported(admin_client, app, fake_google):
    _google, ids = fake_google
    post(admin_client, "/admin/settings", {
        "root_folder": ids["root"], "max_items": "100", "max_depth": "30", "register_profile_limit": "100",
        "max_excel_mb": "15"}, page="/admin/settings")
    with app.app_context():
        from app import settings_store
        settings_store.save({"discovery.max_items": 10}, None)
    r = post(admin_client, "/integration/run", page="/integration/")
    run_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
    f = _findings(app, run_id)
    assert any(x["title"] == "Достигнат е максималниот број ставки" and x["severity"] == "critical" for x in f)


def test_connection_test(admin_client, app, fake_google):
    _google, ids = fake_google
    set_root(admin_client, ids["root"], ids["mm"])
    r = post(admin_client, "/integration/test", page="/integration/", follow_redirects=True)
    page = r.get_data(as_text=True)
    assert "Коренскиот фолдер е достапен" in page and "Google Sheets API работи" in page
    with app.app_context():
        row = db.fetch_one("SELECT * FROM audit_log WHERE action = 'google.connection_tested'")
        assert row["after_data"]["ok"] is True


def test_stale_run_marked_interrupted(app):
    from app.discovery.jobs import mark_stale_runs

    with db.connect(app.config["DATABASE_URL"]) as conn:
        conn.execute("INSERT INTO discovery_runs (status, root_folder_id, heartbeat_at) "
                     "VALUES ('running', 'x', now() - interval '1 hour')")
        assert mark_stale_runs(conn, 10) == 1
        assert conn.execute("SELECT status FROM discovery_runs").fetchone()["status"] == "interrupted"


def test_api_runs(admin_client, app, fake_google):
    _google, ids = fake_google
    run_id = _run(admin_client, ids)
    data = admin_client.get("/api/v1/discovery/runs").get_json()
    assert data["runs"][0]["id"] == run_id and data["runs"][0]["files"] == 15
    fnd = admin_client.get(f"/api/v1/discovery/runs/{run_id}/findings").get_json()
    assert len(fnd["findings"]) > 10
