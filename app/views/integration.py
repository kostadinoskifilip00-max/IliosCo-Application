"""Интеграција со Google Drive: тест на конекција, Discovery и интеграциски извештај."""
from __future__ import annotations

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import audit, db, security, settings_store, timefmt
from ..discovery import analysis as A
from ..discovery import export, jobs, report
from ..discovery.engine import MATCH_LABELS, PHASES, SOURCE_LABELS
from ..google import (
    GoogleApiError,
    GoogleAuthError,
    build_client,
    credentials_status,
    valid_id,
)

bp = Blueprint("integration", __name__, url_prefix="/integration")


@bp.route("/")
@security.require("discovery")
def index():
    jobs.mark_stale_runs(db.get_conn(), current_app.config["DISCOVERY_STALE_MINUTES"])
    settings = settings_store.get_all()
    runs = report.recent_runs(20)
    active = next((r for r in runs if r["status"] in ("queued", "running")), None)
    return render_template(
        "discovery/index.html",
        settings=settings,
        google=credentials_status(current_app.config),
        runs=runs,
        active=active,
        status_labels=report.STATUS_LABELS,
        last_test=_last_test(),
    )


def _last_test():
    return db.fetch_one(
        "SELECT occurred_at, actor_label, summary, after_data FROM audit_log "
        "WHERE action = 'google.connection_tested' ORDER BY id DESC LIMIT 1"
    )


@bp.route("/test", methods=["POST"])
@security.require("discovery", "create")
def test_connection():
    settings = settings_store.get_all()
    results: list[tuple[str, str]] = []  # (ниво, порака)
    ok = True
    try:
        client = build_client(current_app.config)
        results.append(("success", f"Клучот е вчитан: {client.service_account_email}"))
    except GoogleAuthError as exc:
        client = None
        ok = False
        results.append(("error", str(exc)))
    root_id = settings.get("drive.root_folder_id")
    if client is not None:
        if not root_id:
            ok = False
            results.append(("error", "Коренскиот фолдер не е внесен во Поставки."))
        else:
            try:
                root = client.get_file(root_id, fields="id,name,mimeType,driveId,capabilities(canEdit,canShare)")
                if root.get("mimeType") != "application/vnd.google-apps.folder":
                    ok = False
                    results.append(("error", f"„{root.get('name')}“ не е фолдер."))
                else:
                    results.append(("success", f"Коренскиот фолдер е достапен: „{root.get('name')}“"))
                    first = next(iter(client.iter_children(root_id, drive_id=root.get("driveId"))), None)
                    results.append(("success", "Содржината на фолдерот може да се чита." if first is not None
                                    else "Фолдерот е достапен, но е празен (или нема споделена содржина)."))
                    caps = root.get("capabilities") or {}
                    if caps.get("canEdit"):
                        results.append(("warning", ("Service account-от има право за уредување на фолдерот. "
                                                    "Препорака: споделете го само како „Читател“ (Viewer).")))
            except GoogleApiError as exc:
                ok = False
                results.append(("error", f"Коренски фолдер: {exc.human}"))
            except GoogleAuthError as exc:
                ok = False
                results.append(("error", str(exc)))
        mm_id = settings.get("drive.master_mapping_file_id")
        if mm_id and ok:
            try:
                mm = client.get_file(mm_id, fields="id,name,mimeType")
                if mm.get("mimeType") == "application/vnd.google-apps.spreadsheet":
                    tabs = client.spreadsheet_tabs(mm_id)
                    results.append(("success", (f"Master Mapping „{mm.get('name')}“ е достапна ({len(tabs)} таб(ови)); "
                                                "Google Sheets API работи.")))
                else:
                    results.append(("success", f"Master Mapping „{mm.get('name')}“ е достапна."))
            except GoogleApiError as exc:
                ok = False
                results.append(("error", f"Master Mapping: {exc.human}"))
    audit.log("google.connection_tested", entity_type="settings",
              summary="Успешно" if ok else "Неуспешно",
              after={"ok": ok, "messages": [m for _lvl, m in results]})
    for level, message in results:
        flash(message, level)
    return redirect(url_for("integration.index"))


@bp.route("/run", methods=["POST"])
@security.require("discovery", "create")
def run():
    try:
        run_id = jobs.start(current_app._get_current_object(), g.user)
    except jobs.DiscoveryError as exc:
        flash(str(exc), "error")
        return redirect(url_for("integration.index"))
    flash("Discovery е започнат. Страницата се освежува автоматски.", "info")
    return redirect(url_for("integration.run_report", run_id=run_id))


@bp.route("/runs/<int:run_id>")
@security.require("discovery")
def run_report(run_id: int):
    run = report.load_run(run_id)
    if not run:
        abort(404)
    if run["status"] in ("queued", "running"):
        return render_template("discovery/progress.html", run=run, status_labels=report.STATUS_LABELS,
                               phases=list(PHASES))
    data = report.build(run_id)
    return render_template(
        "discovery/report.html",
        r=data,
        status_labels=report.STATUS_LABELS,
        severity_labels=report.SEVERITY_LABELS,
        role_labels=A.ROLE_LABELS,
        kind_labels=A.KIND_LABELS,
        category_labels=A.CATEGORY_LABELS,
        match_labels=MATCH_LABELS,
    )


@bp.route("/runs/<int:run_id>/status")
@security.require("discovery")
def run_status(run_id: int):
    jobs.mark_stale_runs(db.get_conn(), current_app.config["DISCOVERY_STALE_MINUTES"])
    run = db.fetch_one("SELECT id, status, progress, heartbeat_at, error FROM discovery_runs WHERE id = %s",
                       (run_id,))
    if not run:
        abort(404)
    return jsonify({
        "id": run["id"],
        "status": run["status"],
        "status_label": report.STATUS_LABELS.get(run["status"], run["status"]),
        "progress": run["progress"],
        "heartbeat": timefmt.fmt_datetime(run["heartbeat_at"], seconds=True),
        "error": run["error"],
        "finished": run["status"] not in ("queued", "running"),
    })


@bp.route("/runs/<int:run_id>/approve", methods=["POST"])
@security.require("discovery", "approve")
def approve(run_id: int):
    run = report.load_run(run_id)
    if not run:
        abort(404)
    if run["status"] != "completed":
        flash("Може да се потврди само завршен Discovery.", "error")
        return redirect(url_for("integration.run_report", run_id=run_id))
    if run["approved_at"]:
        flash("Овој извештај е веќе потврден.", "info")
        return redirect(url_for("integration.run_report", run_id=run_id))
    if request.form.get("confirm") != "yes":
        flash("Означете дека сте го прегледале извештајот.", "error")
        return redirect(url_for("integration.run_report", run_id=run_id) + "#potvrda")
    note = (request.form.get("note") or "").strip()[:2000] or None
    with db.tx():
        db.execute("UPDATE discovery_runs SET approved_by = %s, approved_at = now(), approval_note = %s WHERE id = %s",
                   (g.user["id"], note, run_id))
        audit.log("discovery.approved", entity_type="discovery_run", entity_id=run_id,
                  summary="Потврдена почетна интеграција", after={"note": note})
    flash("Интеграцијата е потврдена. Извештајот е заклучен и служи како основа за ФАЗА 2.", "success")
    return redirect(url_for("integration.run_report", run_id=run_id))


@bp.route("/runs/<int:run_id>/export.xlsx")
@security.require("discovery")
def export_xlsx(run_id: int):
    run = report.load_run(run_id)
    if not run or run["status"] in ("queued", "running"):
        abort(404)
    data = export.to_xlsx(run_id)
    audit.log("discovery.exported", entity_type="discovery_run", entity_id=run_id, summary="Excel")
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="ilios-discovery-{run_id}.xlsx"'})


@bp.route("/runs/<int:run_id>/export.json")
@security.require("discovery")
def export_json(run_id: int):
    run = report.load_run(run_id)
    if not run or run["status"] in ("queued", "running"):
        abort(404)
    data = export.to_json(run_id)
    audit.log("discovery.exported", entity_type="discovery_run", entity_id=run_id, summary="JSON")
    return Response(data, mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="ilios-discovery-{run_id}.json"'})


@bp.route("/runs/<int:run_id>/files")
@security.require("discovery")
def files(run_id: int):
    run = report.load_run(run_id)
    if not run:
        abort(404)
    q = (request.args.get("q") or "").strip()
    kind = request.args.get("kind") or ""
    category = request.args.get("category") or ""
    mapped = request.args.get("mapped") or ""
    page = max(int(request.args.get("page", 1) or 1), 1)
    per_page = 100
    where = ["i.run_id = %(run)s", "i.kind <> 'folder'"]
    params: dict = {"run": run_id}
    if q:
        where.append("(i.name ILIKE %(q)s OR i.path ILIKE %(q)s OR i.extracted_code ILIKE %(q)s)")
        params["q"] = f"%{q}%"
    if kind in A.KIND_LABELS:
        where.append("i.kind = %(kind)s")
        params["kind"] = kind
    if category in A.CATEGORY_LABELS:
        where.append("i.category = %(cat)s")
        params["cat"] = category
    mapped_sql = ("EXISTS (SELECT 1 FROM discovery_mapping_rows m WHERE m.run_id = i.run_id "
                  "AND m.matched_drive_file_id = i.drive_file_id)")
    if mapped == "yes":
        where.append(mapped_sql)
    elif mapped == "no":
        where.append("NOT " + mapped_sql)
    w = " AND ".join(where)
    total = db.fetch_val(f"SELECT count(*) FROM discovery_items i WHERE {w}", params)
    params.update(limit=per_page, offset=(page - 1) * per_page)
    rows = db.fetch_all(
        f"SELECT i.*, {mapped_sql} AS is_mapped FROM discovery_items i WHERE {w} "
        "ORDER BY i.path LIMIT %(limit)s OFFSET %(offset)s",
        params,
    )
    return render_template("discovery/files.html", run=run, rows=rows, total=total, page=page, per_page=per_page,
                           q=q, kind=kind, category=category, mapped=mapped, kind_labels=A.KIND_LABELS,
                           category_labels=A.CATEGORY_LABELS)


@bp.route("/runs/<int:run_id>/mapping")
@security.require("discovery")
def mapping_rows(run_id: int):
    run = report.load_run(run_id)
    if not run:
        abort(404)
    status = request.args.get("status") or ""
    params: dict = {"run": run_id}
    where = "m.run_id = %(run)s"
    if status in MATCH_LABELS:
        where += " AND m.match_status = %(st)s"
        params["st"] = status
    source = request.args.get("source") or ""
    if source in SOURCE_LABELS:
        where += " AND m.source = %(src)s"
        params["src"] = source
    rows = db.fetch_all(
        f"""
        SELECT m.*, i.name AS file_name, i.path AS file_path, i.web_view_link AS file_link
          FROM discovery_mapping_rows m
          LEFT JOIN discovery_items i ON i.run_id = m.run_id AND i.drive_file_id = m.matched_drive_file_id
         WHERE {where}
         ORDER BY m.source, m.sheet_title, m.row_number
         LIMIT 2000
        """,
        params,
    )
    counts = {r["match_status"]: r["n"] for r in db.fetch_all(
        "SELECT match_status, count(*) AS n FROM discovery_mapping_rows WHERE run_id = %s GROUP BY match_status",
        (run_id,))}
    return render_template("discovery/mapping.html", run=run, rows=rows, status=status, counts=counts,
                           match_labels=MATCH_LABELS, source_labels=SOURCE_LABELS)


def normalize_id_input(value: str) -> str | None:
    pid = A.parse_drive_id(value)
    return pid if pid and valid_id(pid) else None
