"""Регресиски тестови за наодите од независниот преглед на ФАЗА 2 (поправени)."""
from __future__ import annotations

import re
import threading

import pytest

from app import db
from app import reconcile as R
from app.google import GoogleApiError, GoogleAuthError
from tests.conftest import post
from tests.test_documents import _doc, _import, _new_version, _versions, _with_content
from tests.test_multi_mapping import _add_gg_mapping, _settings
from tests.test_multi_mapping import _run as _run2
from tests.test_reconcile import _notices, _reconcile, _setup


def _sql(app, q, *a):
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def test_quota_403_is_temporary_error_not_missing(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    google.errors[ids["pr02"]] = GoogleApiError(403, "User Rate Limit Exceeded", "userRateLimitExceeded")
    c = _reconcile(app, google)
    assert c["missing"] == 0 and c["error"] >= 1 and _notices(app) == []


def test_edit_for_cancelled_draft_is_reported(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    doc = _doc(app, "PR-02")
    _new_version(admin_client, doc["id"], ids["pr02"], "02")
    google.files[ids["pr02"]].update(md5Checksum="bbb2v2", modifiedTime="2026-12-01T08:00:00.000Z")
    assert _reconcile(app, google)["content_changed"] == 0          # нацртот ја оправдува промената
    draft = next(v for v in _versions(app, doc["id"]) if v["status"] == "draft")
    post(admin_client, f"/documents/versions/{draft['id']}/cancel", page=f"/documents/{doc['id']}")
    assert _reconcile(app, google)["content_changed"] == 1          # по откажувањето мора да се пријави
    assert [n["kind"] for n in _notices(app)] == ["content_changed"]


def test_concurrent_runs_open_one_notice(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    google.files[ids["pr02"]].update(md5Checksum="bbb2v9")
    barrier, orig, out = threading.Barrier(2), R._notify, []

    def slow_notify(*a, **kw):
        try:
            barrier.wait(timeout=5)
        except threading.BrokenBarrierError:
            pass
        return orig(*a, **kw)

    def worker():
        try:
            out.append(_reconcile(app, google))
        except Exception as exc:  # noqa: BLE001 — тестот проверува дека нема исклучок
            out.append(exc)

    R._notify = slow_notify
    try:
        ts = [threading.Thread(target=worker) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        R._notify = orig
    assert all(isinstance(o, dict) for o in out), out
    assert len(_notices(app)) == 1


def test_parallel_check_finishing_between_baseline_reads(admin_client, app, fake_google, monkeypatch):
    """Друга проверка (посебна врска со базата) завршува точно меѓу двете читања во _baseline.
    Детерминистички: на стариот код секогаш паѓаше со TypeError; горниот тест го фаќаше само понекогаш."""
    google, ids = fake_google
    _setup(admin_client, app, google, ids)
    google.files[ids["pr02"]].update(md5Checksum="bbb2v9")
    real, parallel = db.fetch_one, []

    def fetch_one(sql, *a, **kw):
        row = real(sql, *a, **kw)
        if not parallel and "FROM reconcile_items" in sql:
            parallel.append(None)                       # само еднаш: по првото читање во _baseline
            t = threading.Thread(target=lambda: parallel.append(_reconcile(app, google)))
            t.start()
            t.join()
        return row

    monkeypatch.setattr(db, "fetch_one", fetch_one)
    out = _reconcile(app, google)
    assert isinstance(parallel[-1], dict) and isinstance(out, dict)
    assert len(_notices(app)) == 1


def test_ifs_autodetect_skips_configured_gg_file(admin_client, app, fake_google):
    google, ids = fake_google
    _add_gg_mapping(google, ids)
    google.files[ids["gg_mm"]]["name"] = "Master Mapping GlobalG.A.P."
    _settings(admin_client, ids, ids["gg_mm"])
    run = _sql(app, "SELECT stats FROM discovery_runs WHERE id = %s", _run2(admin_client))[0]
    assert run["stats"]["mappings"]["ifs"]["status"] == "parsed"
    assert run["stats"]["mappings"]["ifs"]["file_id"] == ids["mm"]
    # Само GG табелата се вика „Master Mapping“: IFS не смее да ја прочита истата.
    google.files[ids["mm"]]["name"] = "ILIOS листа IFS"
    run = _sql(app, "SELECT stats FROM discovery_runs WHERE id = %s", _run2(admin_client))[0]
    assert run["stats"]["mappings"]["ifs"].get("file_id") != ids["gg_mm"]


def test_code_in_both_mappings_becomes_one_document_for_both(admin_client, app, fake_google):
    google, ids = fake_google
    _with_content(google, ids)
    _add_gg_mapping(google, ids)
    _settings(admin_client, ids, ids["gg_mm"])
    run_id = _run2(admin_client)
    post(admin_client, f"/integration/runs/{run_id}/approve", {"note": "ок", "confirm": "yes"},
         page=f"/integration/runs/{run_id}")
    assert _import(admin_client).status_code == 302
    assert _doc(app, "PR-04")["standard"] == "both"


def test_killed_run_is_closed_and_audited(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)

    class Killed(BaseException):
        pass

    def boom(_fid, fields=None):
        raise Killed()

    google.get_file = boom
    with pytest.raises(Killed):
        _reconcile(app, google)
    run = _sql(app, "SELECT finished_at, error FROM reconcile_runs ORDER BY id DESC LIMIT 1")[0]
    assert run["finished_at"] is not None and run["error"].startswith("Прекинато")
    assert _sql(app, "SELECT action FROM audit_log WHERE action = 'reconcile.interrupted'")


def test_auth_error_mid_run_flashes_not_500(admin_client, app, fake_google):
    google, ids = fake_google
    _setup(admin_client, app, google, ids)

    def boom(_fid, fields=None):
        raise GoogleAuthError("Нема врска со Google (ConnectionError).")

    google.get_file = boom
    r = post(admin_client, "/documents/changes/run", page="/documents/changes")
    assert r.status_code == 302
    assert _sql(app, "SELECT action FROM audit_log WHERE action = 'reconcile.interrupted'")


def test_dashboard_counts_rows_of_both_mappings(admin_client, app, fake_google):
    google, ids = fake_google
    _add_gg_mapping(google, ids)
    _settings(admin_client, ids, ids["gg_mm"])
    run_id = _run2(admin_client)
    total = _sql(app, "SELECT count(*) AS n FROM discovery_mapping_rows WHERE run_id = %s", run_id)[0]["n"]
    page = admin_client.get("/").get_data(as_text=True)
    m = re.search(r"<strong>(\d+)</strong><span>редови во Master Mapping", page)
    assert m and int(m.group(1)) == total
