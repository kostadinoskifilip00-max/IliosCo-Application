"""ФАЗА 8: KPI и аналитика (точка 22), Audit Pack (точка 23)."""
from __future__ import annotations

import os

from flask import (
    Blueprint,
    Response,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from .. import audit, gg, pdf, security, timefmt
from .. import doccontrol as D
from .. import kpi as K
from .registers import XLSX_MIME

bp = Blueprint("kpi", __name__, url_prefix="/kpi")


def _selection() -> tuple[str, int]:
    """Стандард и година (IFS) / почетна година на сезоната (GG). Неважечка година → DocError."""
    standard = request.values.get("standard") or "ifs"
    if standard not in K.STANDARDS:
        raise D.DocError("Непознат стандард.")
    raw = (request.values.get("year") or "").strip()
    if raw:
        if not (raw.isascii() and raw.isdigit()) or not 2000 <= int(raw) <= 2100:
            raise D.DocError("Годината не е важечка.")
        return standard, int(raw)
    today = timefmt.today()
    return standard, (gg.season_of(today) if standard == "globalgap" else today.year)


@bp.route("/")
@security.require("kpi")
def index():
    try:
        standard, year = _selection()
        res, prev = K.compute(standard, year), K.compute(standard, year - 1)
    except D.DocError as exc:
        flash(str(exc), "error")
        return render_template("kpi/index.html", res=None, standard=request.values.get("standard") or "ifs",
                               year=None, standards=K.STANDARDS)
    return render_template("kpi/index.html", res=res, prev=prev, standard=standard, year=year,
                           standards=K.STANDARDS, targets=K.targets(standard, year), confirmed=K.confirmations(),
                           not_computed=K.NOT_COMPUTED, restricted=security.can("registers_restricted"))


@bp.route("/export.xlsx")
@security.require("kpi")
def export():
    try:
        standard, year = _selection()
        res, prev = K.compute(standard, year), K.compute(standard, year - 1)
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("kpi.index"))
    audit.log("kpi.exported", entity_type="kpi", summary=f"Извоз на KPI: {K.STANDARDS[standard]} {res['label']}")
    return Response(K.to_xlsx(res, prev, standard), mimetype=XLSX_MIME,
                    headers={"Content-Disposition": f"attachment; filename=kpi-{standard}-{year}.xlsx"})


@bp.route("/export.pdf")
@security.require("kpi")
def export_pdf():
    try:
        standard, year = _selection()
        res, prev = K.compute(standard, year), K.compute(standard, year - 1)
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("kpi.index"))
    audit.log("kpi.exported", entity_type="kpi", summary=f"Извоз на KPI во PDF: {K.STANDARDS[standard]} {res['label']}")
    return pdf.response(K.to_pdf(res, prev, standard, g.user), f"kpi-{standard}-{year}", f"KPI {res['label']}")


@bp.post("/target")
@security.require("kpi", "edit")
def target():
    try:
        K.set_target(request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Целта е зачувана.", "success")
    return redirect(url_for("kpi.index", standard=request.form.get("standard"), year=request.form.get("year")))


@bp.post("/confirm")
@security.require("kpi", "approve")
def confirm():
    try:
        K.confirm_method(request.form.get("code"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Методологијата е потврдена.", "success")
    return redirect(url_for("kpi.index", standard=request.form.get("standard"), year=request.form.get("year")))


# Пакетот го подготвуваат Quality Manager, Management и ревизорот (одговор 11б): право „читање“ на Audit Pack.
@bp.route("/pack", methods=["GET", "POST"])
@security.require("audit_pack")
def pack():
    if request.method == "GET":
        return render_template("kpi/pack.html", standards=K.STANDARDS, today=timefmt.today(),
                               restricted=security.can("registers_restricted"))
    try:
        standard, year = _selection()
        name, path = K.build_pack(standard, year, request.form.get("process", ""), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("kpi.pack"))
    fh = open(path, "rb")  # noqa: SIM115 — ја затвора send_file по одговорот
    os.unlink(path)          # POSIX: датотеката останува отворена додека трае одговорот, па исчезнува
    return send_file(fh, mimetype="application/zip", as_attachment=True, download_name=name)
