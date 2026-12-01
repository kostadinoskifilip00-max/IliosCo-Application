"""JSON API v1 (за идни интеграции). Ги користи истите дозволи и најава."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, g, jsonify, request

from .. import db, security
from ..discovery import report

bp = Blueprint("api", __name__, url_prefix="/api/v1")


@bp.errorhandler(403)
def _forbidden(_e):
    return jsonify({"error": "forbidden", "message": "Немате дозвола."}), 403


@bp.errorhandler(404)
def _not_found(_e):
    return jsonify({"error": "not_found", "message": "Не е пронајдено."}), 404


def _api_auth(module: str, action: str = "read"):
    if g.user is None:
        abort(401)
    if not security.can(module, action):
        abort(403)


@bp.route("/me")
def me():
    if g.user is None:
        return jsonify({"error": "unauthorized", "message": "Најавете се."}), 401
    return jsonify({
        "id": g.user["id"],
        "email": g.user["email"],
        "full_name": g.user["full_name"],
        "roles": security.user_role_codes(g.user["id"]),
        "permissions": {m: sorted(a) for m, a in security.permissions().items() if a},
    })


@bp.route("/discovery/runs")
def runs():
    if g.user is None:
        return jsonify({"error": "unauthorized"}), 401
    _api_auth("discovery")
    out = []
    for r in report.recent_runs(int(request.args.get("limit", 20))):
        out.append({
            "id": r["id"], "status": r["status"], "created_at": r["created_at"].isoformat(),
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            "approved": r["approved_at"] is not None, "root_folder_name": r["root_folder_name"],
            "files": (r["stats"] or {}).get("files"), "folders": (r["stats"] or {}).get("folders"),
        })
    return jsonify({"runs": out})


@bp.route("/discovery/runs/<int:run_id>")
def run(run_id: int):
    if g.user is None:
        return jsonify({"error": "unauthorized"}), 401
    _api_auth("discovery")
    r = report.load_run(run_id)
    if not r:
        abort(404)
    return jsonify(db.to_jsonable({k: r[k] for k in (
        "id", "status", "created_at", "started_at", "finished_at", "root_folder_id", "root_folder_name",
        "master_mapping_file_id", "stats", "error", "approved_at", "approval_note")}))


@bp.route("/discovery/runs/<int:run_id>/findings")
def findings(run_id: int):
    if g.user is None:
        return jsonify({"error": "unauthorized"}), 401
    _api_auth("discovery")
    if not report.load_run(run_id):
        abort(404)
    rows = db.fetch_all(
        f"SELECT id, category, severity, title, detail, drive_file_ids, mapping_row_ids, data "
        f"FROM discovery_findings WHERE run_id = %s ORDER BY {report.SEVERITY_ORDER}, id",
        (run_id,),
    )
    return jsonify({"findings": db.to_jsonable(rows)})


@bp.route("/health")
def health():
    ok = True
    try:
        db.fetch_val("SELECT 1")
    except Exception:  # noqa: BLE001
        ok = False
    return jsonify({"status": "ok" if ok else "error", "database": ok,
                    "version": current_app.config["APP_VERSION"]}), (200 if ok else 503)
