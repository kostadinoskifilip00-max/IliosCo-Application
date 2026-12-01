"""ФАЗА 2: контрола на документи, Master Mapping и Архива А."""
from __future__ import annotations

import io
import re
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import audit, db, reconcile, security
from .. import doccontrol as D
from ..google import GoogleAuthError, build_client

bp = Blueprint("documents", __name__, url_prefix="/documents")


SHA_RE = re.compile(r"^[0-9a-f]{64}$")
EMPTY_MESSAGES = {
    "all": "Нема документи. Преземете ги од Master Mapping или додадете нов документ.",
    "pending": "Нема верзии што чекаат одобрување.",
    "review": "Нема документи со рок за преглед во следните 30 дена.",
    "unfrozen": "Сите документи во сила имаат зачувана копија.",
    "withdrawn": "Нема повлечени документи.",
}


def _client():
    """Google клиент само за читање. Без клуч: јасна порака, а не грешка 500."""
    try:
        return build_client(current_app.config)
    except GoogleAuthError as exc:
        raise D.DocError(f"Апликацијата не е поврзана со Google Drive: {exc}") from exc


def _optional_client():
    try:
        return _client(), None
    except D.DocError as exc:
        return None, str(exc)


def _flash_copy_errors(errors: list[str]) -> None:
    for err in errors[:5]:
        flash(f"Копијата не е зачувана. {err}", "warning")
    if len(errors) > 5:
        flash(f"Уште {len(errors) - 5} датотеки без копија. Видете ја листата „Без копија“.", "warning")


def _back(doc_id: int):
    return redirect(url_for("documents.detail", doc_id=doc_id))


@bp.route("/")
@security.require("document_control")
def index():
    tab = request.args.get("tab", "all")
    q = request.args.get("q", "")
    rows, counts = D.list_documents(tab, q)
    run = D.latest_approved_run()
    return render_template("documents/index.html", rows=rows, counts=counts, tab=tab if tab in D.TABS else "all",
                           q=q, tabs=D.TABS, empty_messages=EMPTY_MESSAGES, approved_run=run,
                           standards=D.STANDARDS, active_module="document_control")


@bp.route("/new", methods=["GET", "POST"])
@security.require("document_control", "create")
def new():
    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        try:
            doc_id = D.create_document(form, g.user, _client())
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash("Документот е создаден со нацрт-верзија. Поднесете ја на одобрување.", "success")
            return _back(doc_id)
    return render_template("documents/new.html", form=form, standards=D.STANDARDS, active_module="document_control")


@bp.route("/<int:doc_id>")
@security.require("document_control")
def detail(doc_id: int):
    doc = D.get_document(doc_id)
    if not doc:
        abort(404)
    return render_template("documents/detail.html", doc=doc, versions=D.versions(doc_id),
                           source=D.provenance(doc_id), standards=D.STANDARDS, change_types=D.CHANGE_TYPES,
                           active_module="document_control")


@bp.post("/<int:doc_id>/versions")
@security.require("document_control", "create")
def add_version(doc_id: int):
    try:
        res = D.add_version(doc_id, request.form, g.user, _client())
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Новата верзија е додадена како нацрт.", "success")
        if res["same_file"] and res["copied"]:
            flash(f"Зачувана е копија од верзија {res['active_label']} пред да се уредува истата датотека.", "success")
        if res["copy_errors"]:
            flash(f"Копија од верзија {res['active_label']} не е зачувана. Следниот пат прво додајте ја новата "
                  "верзија тука, па уредувајте ја датотеката во Drive.", "warning")
            _flash_copy_errors(res["copy_errors"])
    return _back(doc_id)


def _version_action(version_id: int, fn, ok_message: str):
    v = D.get_version(version_id)
    if not v:
        abort(404)
    try:
        fn(v)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(ok_message, "success")
    return _back(v["document_id"])


@bp.post("/versions/<int:version_id>/submit")
@security.require("document_control", "edit")
def submit(version_id: int):
    return _version_action(version_id, lambda v: D.submit_version(version_id, g.user),
                           "Верзијата е поднесена на одобрување.")


@bp.post("/versions/<int:version_id>/cancel")
@security.require("document_control", "edit")
def cancel(version_id: int):
    return _version_action(version_id, lambda v: D.cancel_version(version_id, g.user), "Нацртот е откажан.")


@bp.post("/versions/<int:version_id>/return")
@security.require("document_control", "approve")
def return_version(version_id: int):
    return _version_action(version_id, lambda v: D.return_version(version_id, request.form.get("comment"), g.user),
                           "Верзијата е вратена со коментар.")


@bp.post("/versions/<int:version_id>/approve")
@security.require("document_control", "approve")
def approve(version_id: int):
    v = D.get_version(version_id)
    if not v:
        abort(404)
    if request.form.get("confirm") != "yes":
        flash("Потврдете дека ја прегледавте верзијата пред одобрување.", "error")
        return _back(v["document_id"])
    client, problem = _optional_client()
    try:
        res = D.approve_version(version_id, g.user, client)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        msg = "Верзијата е одобрена и е во сила."
        if res["old_label"]:
            msg += f" Верзија {res['old_label']} е заменета и е во Архива А."
        flash(msg, "success")
        if problem:
            flash(f"{problem} Копиите ќе се зачуваат кога врската ќе работи.", "warning")
        _flash_copy_errors(res["copy_errors"] + res["old_copy_errors"])
    return _back(v["document_id"])


@bp.post("/versions/<int:version_id>/freeze")
@security.require("document_control", "edit")
def freeze(version_id: int):
    v = D.get_version(version_id)
    if not v:
        abort(404)
    if v["status"] not in ("active", "approved"):
        flash("Копија се зема од верзијата што е во сила.", "error")
        return _back(v["document_id"])
    try:
        errors = D.freeze_version(version_id, g.user, _client())
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        if errors:
            _flash_copy_errors(errors)
        else:
            flash("Копијата е зачувана.", "success")
    return _back(v["document_id"])


@bp.post("/freeze-pending")
@security.require("document_control", "edit")
def freeze_pending():
    try:
        res = D.freeze_pending(g.user, _client())
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        msg = f"Зачувани копии: {res['done']}. Без копија уште: {res['left']}"
        msg += f", од кои {res['failing']} со грешка." if res["failing"] else "."
        flash(msg, "warning" if res["errors"] else "success")
        _flash_copy_errors(res["errors"])
        if not res["left"]:
            return redirect(url_for("documents.index"))
    return redirect(url_for("documents.index", tab="unfrozen"))


@bp.post("/<int:doc_id>/withdraw")
@security.require("document_control", "approve")
def withdraw(doc_id: int):
    client, problem = _optional_client()
    try:
        errors = D.withdraw_document(doc_id, request.form.get("reason"), g.user, client)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Документот е повлечен. Верзијата што беше во сила е во Архива А.", "success")
        if problem:
            flash(f"{problem} Копија од последната верзија не е зачувана.", "warning")
        _flash_copy_errors(errors)
    return _back(doc_id)


@bp.route("/import", methods=["GET", "POST"])
@security.require("document_control", "create")
def import_from_discovery():
    run = D.latest_approved_run()
    if request.method == "POST" and run:
        try:
            created = D.import_rows(run["id"], request.form.getlist("row"), g.user)
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash(f"Преземени документи: {len(created)}. Следниот чекор е зачувување на копиите.", "success")
            return redirect(url_for("documents.index"))
    cands = D.import_candidates(run["id"]) if run else []
    summary: dict[str, int] = {}
    for c in cands:
        summary[c["state"]] = summary.get(c["state"], 0) + 1
    return render_template("documents/import.html", run=run, cands=cands, summary=summary,
                           states=D.IMPORT_STATES, active_module="document_control")


@bp.route("/changes")
@security.require("document_control")
def changes():
    last = db.fetch_one("SELECT * FROM reconcile_runs ORDER BY id DESC LIMIT 1")
    return render_template("documents/changes.html", rows=reconcile.open_notices(), kinds=reconcile.KINDS,
                           last=last, active_module="document_control")


# Проверката само чита од Drive и запишува што видела, па ја пушта и ревизорот (читање);
# затворањето е одлука дека промената е во ред, како одобрување.
@bp.post("/changes/run")
@security.require("document_control")
def changes_run():
    try:
        c = reconcile.run(g.user, _client())
    except D.DocError as exc:
        flash(str(exc), "error")
    except GoogleAuthError as exc:
        flash(f"Проверката е прекината: врската со Google не успеа ({exc}). Обидете се повторно.", "error")
    else:
        flash(f"Проверени {c['checked']} од {c['total']} датотеки во сила. Нови известувања: {c['new_notices']}."
              + (f" Привремени грешки кај Google: {c['error']}." if c["error"] else ""),
              "warning" if c["new_notices"] or c["error"] else "success")
    return redirect(url_for("documents.changes"))


@bp.post("/changes/<int:notice_id>/close")
@security.require("document_control", "approve")
def changes_close(notice_id: int):
    try:
        reconcile.close_notice(notice_id, request.form.get("comment"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Известувањето е затворено.", "success")
    return redirect(url_for("documents.changes"))


@bp.route("/archive")
@security.require("document_control")
def archive():
    q = request.args.get("q", "")
    return render_template("documents/archive.html", rows=D.archive_rows(q), q=q, active_module="document_control")


@bp.route("/master-mapping")
@security.require("master_mapping")
def master_mapping():
    return render_template("documents/master_mapping.html", rows=D.master_mapping_rows(), standards=D.STANDARDS,
                           active_module="master_mapping")


@bp.route("/master-mapping.xlsx")
@security.require("master_mapping")
def master_mapping_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Master Mapping"
    ws.append(["Document ID", "Код", "Назив", "Вид", "Стандард", "Верзија", "Во сила од", "Преглед до", "Линк"])
    for c in ws[1]:
        c.font = Font(bold=True)
    rows = D.master_mapping_rows()
    for r in rows:
        ws.append([r["public_id"], r["original_code"], r["title"], r["doc_type"],
                   D.STANDARDS.get(r["standard"] or "", ""), r["version_label"], r["effective_from"],
                   r["review_due"], r["web_view_link"]])
    for col, width in zip("ABCDEFGHI", (14, 12, 48, 16, 18, 10, 12, 12, 60), strict=True):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2, min_col=7, max_col=8):
        for cell in row:
            cell.number_format = "DD.MM.YYYY"
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    with db.tx():
        audit.log("master_mapping.exported", entity_type="master_mapping", summary=f"Excel, {len(rows)} документи")
    return Response(buf.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=master-mapping.xlsx"})


@bp.route("/files/<digest>")
@security.require("document_control")
def stored(digest: str):
    if not SHA_RE.match(digest) or not db.fetch_val("SELECT 1 FROM document_files WHERE frozen_pdf_sha256 = %s OR frozen_source_sha256 = %s",
                        (digest, digest)):
        abort(404)
    f = D.stored_file(digest)
    if not f:
        abort(404)
    name = (request.args.get("name") or "kopija").replace('"', "").replace("/", "-")[:120]
    ascii_name = name.encode("ascii", "ignore").decode() or "kopija"
    ext = D.file_extension(f["mime_type"])
    disp = f"attachment; filename=\"{ascii_name}.{ext}\"; filename*=UTF-8''{quote(name)}.{ext}"
    return Response(bytes(f["content"]), mimetype=f["mime_type"], headers={"Content-Disposition": disp})
