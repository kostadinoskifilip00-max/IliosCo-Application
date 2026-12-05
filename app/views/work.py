"""ФАЗА 10: „+ Задача“: налози и задачи (функционална спецификација од 05.12.2026)."""
from __future__ import annotations

from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import audit, db, pdf, security, timefmt
from .. import doccontrol as D
from .. import registers as R
from .. import work as W

bp = Blueprint("work", __name__, url_prefix="/work")


@bp.app_template_global("work_dashboard")
def work_dashboard():
    return W.summary() if security.can("work") else None


@bp.app_template_global("my_work")
def my_work():
    """Итни и задоцнети задачи на најавениот корисник (број во заглавјето)."""
    if not getattr(g, "user", None) or not security.can("work"):
        return None
    return db.fetch_one("""SELECT count(*) FILTER (WHERE urgency = 'urgent') AS urgent,
                                  count(*) FILTER (WHERE due_on < %s) AS overdue, count(*) AS total
                             FROM work_items WHERE assignee_id = %s AND status IN ('open', 'in_progress', 'postponed')
                              AND (urgency = 'urgent' OR due_on < %s)""",
                        (timefmt.today(), g.user["id"], timefmt.today()))


def _item_or_404(item_id: int) -> dict:
    try:
        return W.get(item_id)
    except D.DocError:
        abort(404)


def _users() -> list[dict]:
    return db.fetch_all("SELECT id, full_name FROM users WHERE is_active ORDER BY full_name")


@bp.route("/")
@security.require("work")
def index():
    tab = request.args.get("tab") or "mine"
    kind = request.args.get("kind") or ""
    q = request.args.get("q") or ""
    rows, counts = W.list_items(tab, g.user["id"], kind, q)
    return render_template("work/index.html", rows=rows, counts=counts, tab=tab if tab in W.TABS else "mine",
                           kind=kind, q=q, tabs=W.TABS, kinds=W.KINDS, status=W.STATUS, urgency=W.URGENCY,
                           today=timefmt.today())


@bp.route("/new")
@security.require("work", "create")
def choose():
    regs = {k: W.register_for(k) for k in W.REGISTER_KINDS}
    return render_template("work/choose.html", kinds=W.KINDS, regs=regs, urgency=W.URGENCY)


@bp.route("/new/<kind>", methods=["GET", "POST"])
@security.require("work", "create")
def new_item(kind: str):
    if kind not in W.KINDS:
        abort(404)
    if request.method == "POST":
        try:
            res = W.create(kind, request.form, request.files.getlist("files"), g.user)
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash(f"Зачувано: {W.KINDS[kind]['doc']} бр. {res['public_no']}.", "success")
            return redirect(url_for("work.detail", item_id=res["id"]))
    reg = W.register_for(kind) if kind in W.REGISTER_KINDS else None
    definitions = db.fetch_all("""SELECT id, code, title, periodicity_text FROM activity_definitions WHERE is_active
                                   ORDER BY code NULLS LAST, title""") if kind == "task" else []
    form = request.form if request.method == "POST" else {"urgency": request.args.get("urgency") or "regular"}
    return render_template("work/form.html", kind=kind, k=W.KINDS[kind], reg=reg, columns=W.form_columns(reg),
                           definitions=definitions, users=_users(), form=form, urgency=W.URGENCY,
                           followups=range(1, W.MAX_FOLLOWUPS + 1), max_files=W.MAX_FILES,
                           needs_register=kind in W.REGISTER_KINDS, date_column=reg["date_column"] if reg else None,
                           today_iso=timefmt.today().isoformat())


@bp.route("/<int:item_id>")
@security.require("work")
def detail(item_id: int):
    item = _item_or_404(item_id)
    rec = None
    if item["record_id"]:
        from .. import register_app as RA
        rec = RA.get_record(item["register_id"], item["record_id"])
    return render_template("work/detail.html", item=item, k=W.KINDS[item["kind"]], files=W.files(item_id),
                           children=W.children(item_id), rec=rec,
                           rec_headers=R.column_names({"id": item["register_id"], "mode": "app"}, [rec]) if rec else [],
                           status=W.STATUS, urgency=W.URGENCY, kinds=W.KINDS, needs_files=item["kind"] in W.NEEDS_FILES,
                           today=timefmt.today())


@bp.post("/<int:item_id>/status")
@security.require("work", "edit")
def set_status(item_id: int):
    item = _item_or_404(item_id)
    status = request.form.get("status") or ""
    try:
        W.set_status(item_id, status, request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"{item['public_no']}: {W.STATUS[status][0]}.", "success")
    return redirect(url_for("work.detail", item_id=item_id))


@bp.post("/<int:item_id>/files")
@security.require("work", "create")
def add_files(item_id: int):
    _item_or_404(item_id)
    try:
        n = W.add_files(item_id, request.files.getlist("files"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Прикачени датотеки: {n}.", "success")
    return redirect(url_for("work.detail", item_id=item_id))


@bp.route("/<int:item_id>/files/<int:file_id>")
@security.require("work")
def file(item_id: int, file_id: int):
    f = W.get_file(item_id, file_id)
    if not f:
        abort(404)
    ascii_name = f["file_name"].encode("ascii", "ignore").decode().replace('"', "") or "file"
    return Response(bytes(f["content"]), mimetype=f["mime_type"],
                    headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; "
                                                    f"filename*=UTF-8''{quote(f['file_name'])}"})


@bp.route("/<int:item_id>.pdf")
@security.require("work")
def item_pdf(item_id: int):
    item = _item_or_404(item_id)
    with db.tx():
        audit.log("work.exported", entity_type="work_item", entity_id=item_id,
                  summary=f"{item['public_no']} во PDF")
    return pdf.response(W.item_pdf(item, g.user), f"zadaca-{item['public_no']}", item["public_no"])


@bp.route("/settings", methods=["GET", "POST"])
@security.require("work", "approve")
def settings():
    if request.method == "POST":
        try:
            for kind in W.REGISTER_KINDS:
                raw = (request.form.get(kind) or "").strip()
                current = W.register_for(kind)
                new = int(raw) if raw.isdigit() else None
                if (current["id"] if current else None) != new:
                    added = W.set_register(kind, new, g.user)
                    if added:
                        flash(f"„{W.KINDS[kind]['label']}“: додадени колони {', '.join(added)}.", "success")
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash("Поставките за задачите се зачувани.", "success")
            return redirect(url_for("work.settings"))
    regs = db.fetch_all("SELECT id, name, standard FROM registers WHERE mode = 'app' ORDER BY standard, name")
    return render_template("work/settings.html", regs=regs, current={k: W.register_for(k) for k in W.REGISTER_KINDS},
                           kinds=W.KINDS, register_kinds=W.REGISTER_KINDS, standards=R.STANDARDS)
