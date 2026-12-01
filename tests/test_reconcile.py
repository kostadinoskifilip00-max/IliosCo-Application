"""ФАЗА 2: Reconciliation — документите во сила наспроти Drive (симулиран Drive)."""
from __future__ import annotations

import psycopg
import pytest

from app import db
from app import reconcile as R
from app.google import GoogleApiError
from tests.conftest import post
from tests.test_documents import _doc, _import, _new_version, _run, _with_content


def _setup(client, app, google, ids):
    _with_content(google, ids)
    _run(client, ids)
    assert _import(client).status_code == 302
    post(client, "/documents/freeze-pending", page="/documents/")


def _reconcile(app, google, **kw):
    with app.test_request_context():
        try:
            return R.run(None, google, **kw)
        finally:
            db.close_conn()


def _notices(app):
    with app.app_context():
        return db.fetch_all("""SELECT n.*, d.original_code FROM reconcile_notices n
                                 JOIN document_files f ON f.id = n.document_file_id
                                 JOIN document_versions v ON v.id = f.document_version_id
                                 JOIN documents d ON d.id = v.document_id ORDER BY n.id""")


def test_each_kind_of_drift_is_reported_once(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    first = _reconcile(app, google)
    assert first["checked"] == first["total"] > 0 and first["unchanged"] == first["total"]
    assert _notices(app) == []

    google.files[ids["pr02"]].update(md5Checksum="bbb2v9", modifiedTime="2026-12-01T10:00:00.000Z")
    google.files[ids["pr01"]].update(name="PR-01 преименувана.docx", parents=["1NewFolder000000000000000000000"])
    google.errors[ids["f05"]] = GoogleApiError(404, "File not found", "notFound")
    google.files[ids["pr04"]]["trashed"] = True
    for k in ("md5Checksum", "modifiedTime"):
        google.files[ids["gg01"]].pop(k)
    c = _reconcile(app, google)
    assert (c["content_changed"], c["moved"], c["missing"], c["unknown"]) == (1, 1, 2, 1)
    got = {(n["original_code"], n["kind"]) for n in _notices(app)}
    assert ("PR-02", "content_changed") in got and ("PR-01", "moved") in got
    assert {k for _c, k in got} == {"content_changed", "moved", "missing", "unknown"} and len(got) == 5

    # Истата состојба повторно: ниту едно ново известување.
    again = _reconcile(app, google)
    assert again["new_notices"] == 0 and len(_notices(app)) == 5
    page = admin_client.get("/documents/changes").get_data(as_text=True)
    assert "Содржината е изменета без нова верзија" in page and "PR-01 преименувана.docx" in page
    assert "5 промени во Drive" in admin_client.get("/").get_data(as_text=True)


def test_temporary_google_error_is_not_a_notice(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    google.errors[ids["pr02"]] = GoogleApiError(503, "Backend Error", "backendError")
    c = _reconcile(app, google)
    assert c["error"] == 1 and c["new_notices"] == 0 and _notices(app) == []


def test_edit_for_a_new_version_in_preparation_is_not_drift(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    doc = _doc(app, "PR-02")
    _new_version(admin_client, doc["id"], ids["pr02"], "02")
    google.files[ids["pr02"]].update(md5Checksum="bbb2v2", modifiedTime="2026-12-01T08:00:00.000Z")
    c = _reconcile(app, google)
    assert c["content_changed"] == 0 and _notices(app) == []


def test_batch_limit_checks_the_oldest_first(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    a = _reconcile(app, google, limit=2)
    assert a["checked"] == 2 and a["total"] > 2
    _reconcile(app, google, limit=2)
    with app.app_context():
        per_file = db.fetch_all("SELECT document_file_id, count(*) AS n FROM reconcile_items GROUP BY 1")
    assert len(per_file) == 4 and all(r["n"] == 1 for r in per_file)


def test_closing_needs_a_comment_and_approval_and_is_audited(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    google.files[ids["pr02"]].update(md5Checksum="bbb2v9")
    r = post(admin_client, "/documents/changes/run", page="/documents/changes", follow_redirects=True)
    assert "Нови известувања: 1" in r.get_data(as_text=True)
    nid = _notices(app)[0]["id"]

    r = post(admin_client, f"/documents/changes/{nid}/close", {"comment": " "}, page="/documents/changes",
             follow_redirects=True)
    assert "Напишете што е направено" in r.get_data(as_text=True) and _notices(app)[0]["status"] == "open"
    post(admin_client, f"/documents/changes/{nid}/close", {"comment": "Додадена нова верзија в03"},
         page="/documents/changes")
    n = _notices(app)[0]
    assert n["status"] == "closed" and n["close_comment"] == "Додадена нова верзија в03" and n["closed_by"]
    with app.app_context():
        acts = [r["action"] for r in db.fetch_all(
            "SELECT action FROM audit_log WHERE action LIKE 'reconcile.%%' ORDER BY id")]
    assert acts == ["reconcile.notice_opened", "reconcile.completed", "reconcile.notice_closed"]

    # Затвореното останува затворено и не се отвора повторно за истата промена.
    assert _reconcile(app, google)["new_notices"] == 0
    with psycopg.connect(app.config["DATABASE_URL"], autocommit=True) as conn:
        for sql in ("DELETE FROM reconcile_notices", "UPDATE reconcile_notices SET close_comment = 'x'",
                    "DELETE FROM reconcile_items", "TRUNCATE reconcile_notices CASCADE"):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute(sql)


def test_operator_sees_and_runs_but_cannot_close(admin_client, app, fake_google):
    from tests.test_documents import _as_user

    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    google.files[ids["pr02"]].update(md5Checksum="bbb2v9")
    _reconcile(app, google)
    nid = _notices(app)[0]["id"]
    _as_user(admin_client, "ops@ilios.mk", "operator")
    client = admin_client
    assert client.get("/documents/changes").status_code == 200
    r = post(client, f"/documents/changes/{nid}/close", {"comment": "ок"}, page="/documents/changes")
    assert r.status_code == 403 and _notices(app)[0]["status"] == "open"
