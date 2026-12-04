"""ФАЗА 6: лабораториски анализи, критериуми, предупредувања и тренд (точка 19)."""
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

from .. import audit, db, pdf, security
from .. import doccontrol as D
from .. import laboratory as L
from ..google import GoogleAuthError
from .documents import _client
from .registers import XLSX_MIME, _filters

bp = Blueprint("lab", __name__, url_prefix="/laboratory")


def _analysis(aid: int) -> dict:
    a = L.get_analysis(aid)
    if not a:
        abort(404)
    return a


def _lab_filters() -> dict:
    f = _filters()
    f["category"] = request.args.get("category") or ""
    return f


@bp.route("/")
@security.require("laboratory")
def index():
    f = _lab_filters()
    return render_template("laboratory/index.html", rows=L.list_analyses(f), f=f, categories=L.CATEGORIES,
                           n_warnings=len(L.warnings()), i4=L.i4_after_switch(security.can("registers_restricted")), active_module="laboratory")


@bp.route("/export.xlsx")
@security.require("laboratory")
def export():
    rows = L.list_analyses(_lab_filters())
    data = L.export_xlsx(rows)
    with db.tx():
        audit.log("lab.exported", entity_type="lab_analysis", summary=f"Извоз во Excel: {len(rows)} анализи",
                  after={"args": request.args.to_dict()})
    return Response(data, mimetype=XLSX_MIME,
                    headers={"Content-Disposition": "attachment; filename=\"laboratorija.xlsx\"; "
                                                    f"filename*=UTF-8''{quote('лабораторија')}.xlsx"})


@bp.route("/export.pdf")
@security.require("laboratory")
def export_pdf():
    rows = L.list_analyses(_lab_filters())
    d = pdf.Doc("Лабораториски анализи", g.user, landscape=True)
    d.table(L.EXPORT_HEAD, [["" if v is None else str(v).replace(".", ",") if isinstance(v, float) else v for v in line]
                            for line in L.export_lines(rows)],
            widths=(10, 20, 26, 18, 18, 24, 18, 22, 16, 13, 12, 12, 30, 20, 18), size=7)
    with db.tx():
        audit.log("lab.exported", entity_type="lab_analysis", summary=f"Извоз во PDF: {len(rows)} анализи",
                  after={"args": request.args.to_dict()})
    return pdf.response(d, "laboratorija", "лабораторија")


@bp.route("/new", methods=["GET", "POST"])
@security.require("laboratory", "create")
def new():
    if request.method == "POST":
        try:
            aid = L.create_analysis(request.form, g.user, _client() if request.form.get("drive") else None)
        except D.DocError as exc:
            flash(str(exc), "error")
        except GoogleAuthError as exc:
            flash(f"Врската со Google не успеа: {exc}", "error")
        else:
            flash("Анализата е внесена. Додадете ги резултатите.", "success")
            return redirect(url_for("lab.detail", aid=aid))
    return render_template("laboratory/new.html", form=request.form, categories=L.CATEGORIES,
                           active_module="laboratory")


@bp.route("/<int:aid>")
@security.require("laboratory")
def detail(aid: int):
    return render_template("laboratory/detail.html", a=_analysis(aid), results=L.results(aid),
                           categories=L.CATEGORIES, conformity=L.CONFORMITY, active_module="laboratory")


@bp.post("/<int:aid>/results")
@security.require("laboratory", "create")
def add_result(aid: int):
    _analysis(aid)
    try:
        r = L.add_result(aid, request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Резултатот е внесен ({L.CONFORMITY[r['conformity']]}).",
              "warning" if r["conformity"] == "non_conforming" else "success")
    return redirect(url_for("lab.detail", aid=aid))


@bp.post("/<int:aid>/results/<int:rid>/delete")
@security.require("laboratory", "create")
def delete_result(aid: int, rid: int):
    _analysis(aid)
    try:
        L.delete_result(aid, rid, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Резултатот е избришан.", "success")
    return redirect(url_for("lab.detail", aid=aid))


@bp.post("/<int:aid>/confirm")
@security.require("laboratory", "approve")
def confirm(aid: int):
    _analysis(aid)
    try:
        c = L.confirm_analysis(aid, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Потврдено. Усогласени: {c['ok']}, неусогласени: {c['bad']}, неоценети: {c['unrated']}.",
              "warning" if c["bad"] else "success")
    return redirect(url_for("lab.detail", aid=aid))


@bp.route("/<int:aid>/report")
@security.require("laboratory")
def report(aid: int):
    a = _analysis(aid)
    f = D.stored_file(a["report_sha256"]) if a["report_sha256"] else None
    if not f:
        abort(404)
    name = (a["report_name"] or "izvestaj").replace('"', "").replace("/", "-")[:120]
    ascii_name = name.encode("ascii", "ignore").decode() or "izvestaj"
    return Response(bytes(f["content"]), mimetype=f["mime_type"],
                    headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"})


@bp.route("/criteria", methods=["GET", "POST"])
@security.require("laboratory")
def criteria():
    if request.method == "POST":
        if not security.can("laboratory", "create"):
            abort(403)
        try:
            L.create_criterion(request.form, g.user)
        except D.DocError as exc:
            flash(str(exc), "error")
            return render_template("laboratory/criteria.html", rows=L.criteria(), form=request.form,
                                   categories=L.CATEGORIES, active_module="laboratory")
        flash("Критериумот е внесен. Важи дури откако ќе се одобри.", "success")
        return redirect(url_for("lab.criteria"))
    return render_template("laboratory/criteria.html", rows=L.criteria(), form={}, categories=L.CATEGORIES,
                           active_module="laboratory")


@bp.post("/criteria/<int:cid>/approve")
@security.require("laboratory", "approve")
def approve_criterion(cid: int):
    try:
        L.approve_criterion(cid, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Критериумот е одобрен. Важи за новите и непотврдените резултати.", "success")
    return redirect(url_for("lab.criteria"))


@bp.post("/criteria/<int:cid>/retire")
@security.require("laboratory", "approve")
def retire_criterion(cid: int):
    try:
        L.retire_criterion(cid, request.form.get("reason"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Критериумот е повлечен.", "success")
    return redirect(url_for("lab.criteria"))


@bp.route("/warnings")
@security.require("laboratory")
def warnings():
    return render_template("laboratory/warnings.html", rows=L.warnings(), categories=L.CATEGORIES,
                           active_module="laboratory")


@bp.route("/trend")
@security.require("laboratory")
def trend():
    p = (request.args.get("parameter") or "").strip()
    return render_template("laboratory/trend.html", parameters=L.parameters(), parameter=p,
                           rows=L.trend(p) if p else [], conformity=L.CONFORMITY, categories=L.CATEGORIES,
                           active_module="laboratory")
