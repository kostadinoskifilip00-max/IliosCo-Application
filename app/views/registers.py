"""ФАЗА 3: регистри (точка 7) и годишна архива (точки 6Б и 8)."""
from __future__ import annotations

import datetime as dt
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
from .. import register_app as RA
from .. import registers as R
from ..google import GoogleAuthError
from .documents import _client

bp = Blueprint("registers", __name__, url_prefix="/registers")
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _register(reg_id: int) -> dict:
    reg = db.fetch_one("SELECT * FROM registers WHERE id = %s", (reg_id,))
    if not reg:
        abort(404)
    if reg["restricted"] and not security.can("registers_restricted", "read"):
        abort(403)
    return reg


def _valid_year(value) -> bool:
    return str(value or "").isascii() and str(value).isdigit() and 2000 <= int(value) <= 2100


def _filters() -> dict:
    a = request.args
    year = a.get("year") or ""
    this = timefmt.today().year
    y = {"current": this, "previous": this - 1}.get(year) or (int(year) if _valid_year(year) else None)

    def day(key):
        try:
            return dt.date.fromisoformat(a.get(key) or "")
        except ValueError:
            return None
    return {"year": y, "year_raw": year, "from": day("from"), "to": day("to"), "status": a.get("status") or "",
            "responsible": a.get("responsible") or "", "q": (a.get("q") or "").strip(), "nodate": a.get("tab") == "nodate",
            "hide_voided": a.get("hide_voided") == "1"}


@bp.route("/")
@security.require("registers")
def index():
    return render_template("registers/index.html", rows=R.visible_registers(security.can("registers_restricted")),
                           standards=R.STANDARDS, modes=R.MODES)


@bp.route("/new", methods=["GET", "POST"])
@security.require("registers", "create")
def new():
    if request.method == "POST":
        try:
            rid = R.save_register(request.form, g.user)
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash("Регистарот е додаден. Додадете ги колоните." if request.form.get("mode") == "app"
                  else "Регистарот е додаден. Додадете извор (датотека и таб во Drive).", "success")
            return redirect(url_for("registers.detail", reg_id=rid))
    return render_template("registers/form.html", reg=None, form=request.form, standards=R.STANDARDS, modes=R.MODES)


@bp.route("/<int:reg_id>/edit", methods=["GET", "POST"])
@security.require("registers", "edit")
def edit(reg_id: int):
    reg = _register(reg_id)
    if request.method == "POST":
        try:
            R.save_register(request.form, g.user, reg_id)
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash("Регистарот е зачуван." if reg["mode"] == "app"
                  else "Регистарот е зачуван. Промената на колоните важи од следната синхронизација.", "success")
            return redirect(url_for("registers.detail", reg_id=reg_id))
    doc = db.fetch_val("SELECT public_id FROM documents WHERE id = %s", (reg["document_id"],)) if reg["document_id"] else ""
    modes = {"app": R.MODES["app"]} if reg["mode"] == "app" else {k: v for k, v in R.MODES.items() if k != "app"}
    return render_template("registers/form.html", reg=reg, form=request.form or {**reg, "document": doc},
                           standards=R.STANDARDS, modes=modes)


@bp.post("/<int:reg_id>/sources")
@security.require("registers", "edit")
def add_source(reg_id: int):
    _register(reg_id)
    try:
        R.add_source(reg_id, request.form.get("drive"), request.form.get("sheet_title"),
                     (request.form.get("header_row") or "").strip() or None, _client())
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Изворот е додаден.", "success")
    return redirect(url_for("registers.detail", reg_id=reg_id))


@bp.route("/<int:reg_id>")
@security.require("registers")
def detail(reg_id: int):
    reg = _register(reg_id)
    f = _filters()
    rows = R.records(reg, f)
    choices = {k: [r[k] for r in db.fetch_all(f"SELECT DISTINCT {k} FROM register_records WHERE register_id = %s "
                                               f"AND {k} IS NOT NULL ORDER BY 1", (reg_id,))]
               for k in ("status", "responsible") if reg[f"{k}_column"]}
    years = [int(r["y"]) for r in db.fetch_all("SELECT DISTINCT extract(year FROM occurred_on) AS y FROM register_records "
                                               "WHERE register_id = %s AND occurred_on IS NOT NULL ORDER BY 1 DESC", (reg_id,))]
    in_app = reg["mode"] == "app"
    return render_template(
        "registers/detail.html", reg=reg, f=f, rows=rows[:500], total=len(rows),
        headers=R.column_names(reg, rows[:500]), columns=R.columns(reg) if in_app else [], kinds=RA.KINDS,
        move=db.fetch_one("""SELECT m.*, u.full_name FROM register_moves m JOIN users u ON u.id = m.moved_by
                              WHERE m.register_id = %s""", (reg_id,)) if in_app else None,
        move_files={mf["source_id"]: mf for mf in db.fetch_all(
            "SELECT * FROM register_move_files WHERE register_id = %s", (reg_id,))} if in_app else {},
        choices=choices, years=years, standards=R.STANDARDS, modes=R.MODES,
        sources=db.fetch_all("SELECT * FROM register_sources WHERE register_id = %s ORDER BY id", (reg_id,)),
        nodate=db.fetch_val("SELECT count(*) FROM register_records WHERE register_id = %s AND occurred_on IS NULL",
                            (reg_id,)),
        notices=db.fetch_all("""SELECT n.*, p.label FROM register_notices n JOIN periods p ON p.id = n.period_id
                                 WHERE n.register_id = %s AND n.status = 'open' ORDER BY n.id""", (reg_id,)),
        doc=db.fetch_one("SELECT id, public_id, title FROM documents WHERE id = %s", (reg["document_id"],))
        if reg["document_id"] else None)


@bp.route("/<int:reg_id>/export.xlsx")
@security.require("registers")
def export(reg_id: int):
    reg = _register(reg_id)
    rows = R.records(reg, _filters())
    audit.log("register.exported", entity_type="register", entity_id=reg_id, summary=f"{R.label(reg)}: Excel, {len(rows)} редови",
              after={k: str(v) for k, v in _filters().items() if v})
    return Response(R.to_xlsx(reg, rows), mimetype=XLSX_MIME,
                    headers={"Content-Disposition": f"attachment; filename=register-{reg_id}.xlsx; "
                                                    f"filename*=UTF-8''{quote(reg['name'][:80])}.xlsx"})


PDF_MAX_ROWS = 2000      # PDF е чист Python (околу 7 s на 1.000 реда); поголемите извози се во Excel


# Синхронизацијата само чита од Drive и го освежува огледалото, па ја пушта и ревизорот (читање).
@bp.route("/<int:reg_id>/export.pdf")
@security.require("registers")
def export_pdf(reg_id: int):
    reg = _register(reg_id)
    f = _filters()
    rows = R.records(reg, f)
    if len(rows) > PDF_MAX_ROWS:
        flash(f"PDF е ограничен на {PDF_MAX_ROWS} редови (избрани: {len(rows)}). "
              "Стеснете ги филтрите или користете Excel.", "error")
        return redirect(url_for("registers.detail", reg_id=reg_id, **request.args))
    names = {"year": "година", "from": "од", "to": "до", "status": "статус", "responsible": "одговорен",
             "q": "пребарување", "nodate": "само без датум", "hide_voided": "без поништени"}
    shown = ", ".join(names[k] if v is True else f"{names[k]}: {timefmt.fmt_date(v) if isinstance(v, dt.date) else v}"
                      for k, v in f.items() if v and k in names)
    audit.log("register.exported", entity_type="register", entity_id=reg_id, summary=f"{R.label(reg)}: PDF, {len(rows)} редови",
              after={k: str(v) for k, v in f.items() if v})
    return pdf.response(R.to_pdf(reg, rows, g.user, shown), f"register-{reg_id}", reg["name"])


@bp.post("/sync")
@security.require("registers")
def sync():
    reg_id = request.form.get("register", type=int)
    if reg_id:
        _register(reg_id)  # ограничен регистар: само со право registers_restricted
    try:
        res = R.sync(g.user, _client(), register_id=reg_id,
                     include_restricted=security.can("registers_restricted"))
    except (D.DocError, GoogleAuthError) as exc:
        flash(f"Синхронизацијата не успеа: {exc}", "error")
    else:
        msgs = list(dict.fromkeys(res["messages"]))
        flash(f"Синхронизирани извори: {res['sources']}, редови: {res['rows']}."
              + (f" Со грешка: {res['errors']} (види кај изворите): " + " ".join(msgs[:3])
                 + (f" … и уште {len(msgs) - 3}." if len(msgs) > 3 else "") if res["errors"] else "")
              + (f" Нови известувања за затворен период: {res['notices']}." if res["notices"] else "")
              + (f" Уште {res['left']} извори: кликнете повторно." if res["left"] else ""),
              "warning" if res["errors"] or res["notices"] or res["left"] else "success")
    return redirect(url_for("registers.detail", reg_id=reg_id) if reg_id else url_for("registers.index"))


@bp.post("/notices/<int:notice_id>/close")
@security.require("registers", "approve")
def close_notice(notice_id: int):
    reg_id = db.fetch_val("SELECT register_id FROM register_notices WHERE id = %s", (notice_id,)) or abort(404)
    _register(reg_id)
    try:
        R.close_notice(notice_id, request.form.get("comment"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Известувањето е затворено.", "success")
    return redirect(url_for("registers.detail", reg_id=reg_id))


# ------------------------------------------------------------------ годишна архива (Архива Б)
@bp.route("/archive")
@security.require("annual_archive")
def archive():
    periods = db.fetch_all("SELECT p.*, u.full_name AS closed_by_name FROM periods p "
                           "LEFT JOIN users u ON u.id = p.closed_by ORDER BY p.standard, p.start_date DESC")
    files = db.fetch_all("""SELECT f.*, r.name, r.restricted FROM register_period_files f
                              JOIN registers r ON r.id = f.register_id ORDER BY r.name""")
    ok = security.can("registers_restricted")
    return render_template("registers/archive.html", periods=periods, standards=R.STANDARDS,
                           files=[x for x in files if ok or not x["restricted"]], this_year=timefmt.today().year)


@bp.route("/archive/prepare")
@security.require("annual_archive")
def prepare():
    standard, year = request.args.get("standard"), request.args.get("year")
    if standard not in R.STANDARDS or not _valid_year(year):
        flash("Изберете стандард и година (2000–2100).", "error")
        return redirect(url_for("registers.archive"))
    try:
        report = R.closing_report(standard, int(year))
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("registers.archive"))
    # Без право за ограничени регистри: само нивниот број, без називи и бројки.
    hidden = 0 if security.can("registers_restricted") else sum(r["restricted"] for r in report["registers"])
    if hidden:
        report = {**report, "registers": [r for r in report["registers"] if not r["restricted"]]}
    return render_template("registers/closing.html", report=report, standards=R.STANDARDS, hidden=hidden)


@bp.post("/archive/close")
@security.require("annual_archive", "approve")
def close():
    standard, year = request.form.get("standard"), request.form.get("year")
    if standard not in R.STANDARDS or not _valid_year(year) or request.form.get("confirm") != "yes":
        flash("Потврдете го затворањето.", "error")
        return redirect(url_for("registers.archive"))
    try:
        R.close_period(standard, int(year), (request.form.get("note") or "").strip() or None, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("registers.prepare", standard=standard, year=year))
    flash("Периодот е затворен. Редовите се заклучени, а копиите се зачувани.", "success")
    return redirect(url_for("registers.archive"))


@bp.route("/archive/<int:period_id>/<int:reg_id>.xlsx")
@security.require("annual_archive")
def frozen(period_id: int, reg_id: int):
    reg = _register(reg_id)
    sha = db.fetch_val("SELECT sha256 FROM register_period_files WHERE period_id = %s AND register_id = %s",
                       (period_id, reg_id)) or abort(404)
    f = D.stored_file(sha)
    return Response(bytes(f["content"]), mimetype=XLSX_MIME,
                    headers={"Content-Disposition": f"attachment; filename=arhiva-{period_id}-{reg_id}.xlsx; "
                                                    f"filename*=UTF-8''{quote(reg['name'][:80])}.xlsx"})


# ------------------------------------------------------------------ ФАЗА 10: регистри во апликацијата
def _record_or_404(reg_id: int, rec_id: int) -> dict:
    try:
        return RA.get_record(reg_id, rec_id)
    except D.DocError:
        abort(404)


@bp.route("/<int:reg_id>/move", methods=["GET", "POST"])
@security.require("registers", "approve")
def move(reg_id: int):
    reg = _register(reg_id)
    if request.method == "POST":
        try:
            n = RA.move_register(reg_id, request.form, g.user, _client())
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash(f"Регистарот е префрлен во апликацијата: {n} записи. Отсега записите се внесуваат тука, а Excel "
                  "датотеката останува во Drive како архива.", "success")
            return redirect(url_for("registers.detail", reg_id=reg_id))
    return render_template("registers/move.html", reg=reg, p=RA.move_preview(reg_id), kinds=RA.KINDS)


@bp.post("/<int:reg_id>/columns")
@security.require("registers", "edit")
def add_column(reg_id: int):
    _register(reg_id)
    try:
        RA.add_column(reg_id, request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Колоната е додадена.", "success")
    return redirect(url_for("registers.detail", reg_id=reg_id) + "#koloni")


def _form_values(reg: dict, rec: dict | None) -> dict:
    """Вредностите за формата: од внесот (по грешка) или од записот; датумите за <input type=date>."""
    if request.method == "POST":
        return request.form
    if not rec:
        return {}
    vals, out = dict(rec["cells"]), {}
    for c in R.columns(reg):
        v = vals.get(c["name"], "")
        if c["kind"] == "date" and R.parse_date(v):
            v = R.parse_date(v).isoformat()
        out[f"c{c['position']}"] = v
    return out


@bp.route("/<int:reg_id>/records/new", methods=["GET", "POST"])
@security.require("registers", "create")
def record_new(reg_id: int):
    reg = _register(reg_id)
    if reg["mode"] != "app":
        flash("Записите се внесуваат само во регистар што се води во апликацијата.", "error")
        return redirect(url_for("registers.detail", reg_id=reg_id))
    if request.method == "POST":
        try:
            res = RA.add_record(reg_id, request.form, g.user)
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash(f"Записот бр. {res['entry_no']} е внесен.", "success")
            if request.form.get("next") == "new":
                return redirect(url_for("registers.record_new", reg_id=reg_id))
            return redirect(url_for("registers.record", reg_id=reg_id, rec_id=res["id"]))
    return render_template("registers/record_form.html", reg=reg, rec=None, columns=R.columns(reg),
                           values=_form_values(reg, None))


@bp.route("/<int:reg_id>/records/<int:rec_id>")
@security.require("registers")
def record(reg_id: int, rec_id: int):
    reg = _register(reg_id)
    rec = _record_or_404(reg_id, rec_id)
    return render_template("registers/record.html", reg=reg, rec=rec, headers=R.column_names(reg, [rec]),
                           values=dict(rec["cells"]), history=RA.history(rec_id), ref=R.ref(rec))


@bp.route("/<int:reg_id>/records/<int:rec_id>/edit", methods=["GET", "POST"])
@security.require("registers", "edit")
def record_edit(reg_id: int, rec_id: int):
    reg = _register(reg_id)
    rec = _record_or_404(reg_id, rec_id)
    if request.method == "POST":
        try:
            RA.edit_record(reg_id, rec_id, request.form, g.user)
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash(f"Записот бр. {rec['entry_no']} е изменет.", "success")
            return redirect(url_for("registers.record", reg_id=reg_id, rec_id=rec_id))
    return render_template("registers/record_form.html", reg=reg, rec=rec, columns=R.columns(reg),
                           values=_form_values(reg, rec))


@bp.post("/<int:reg_id>/records/<int:rec_id>/void")
@security.require("registers", "edit")
def record_void(reg_id: int, rec_id: int):
    _register(reg_id)
    rec = _record_or_404(reg_id, rec_id)
    try:
        RA.void_record(reg_id, rec_id, request.form.get("reason"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Записот бр. {rec['entry_no']} е поништен. Останува видлив, со причината.", "success")
    return redirect(url_for("registers.record", reg_id=reg_id, rec_id=rec_id))


@bp.route("/<int:reg_id>/records/<int:rec_id>.pdf")
@security.require("registers")
def record_pdf(reg_id: int, rec_id: int):
    reg = _register(reg_id)
    rec = _record_or_404(reg_id, rec_id)
    with db.tx():
        audit.log("register.record_exported", entity_type="register_record", entity_id=rec_id,
                  summary=f"{R.label(reg)}: запис бр. {rec['entry_no']} во PDF")
    return pdf.response(RA.record_pdf(reg, rec, g.user), f"register-{reg_id}-{rec['entry_no']}",
                        f"{reg['name']} {rec['entry_no']}")


@bp.route("/<int:reg_id>/move-files/<int:source_id>")
@security.require("registers")
def move_file(reg_id: int, source_id: int):
    """Копијата од Excel датотеката во моментот на префрлањето (доказ)."""
    reg = _register(reg_id)
    f = db.fetch_one("""SELECT m.sha256, m.mime_type, s.file_name FROM register_move_files m
                         JOIN register_sources s ON s.id = m.source_id
                        WHERE m.register_id = %s AND m.source_id = %s""", (reg_id, source_id))
    if not f:
        abort(404)
    data = D.stored_file(f["sha256"])
    name = f["file_name"] if f["file_name"].lower().endswith(".xlsx") else f"{f['file_name']}.xlsx"
    with db.tx():
        audit.log("register.exported", entity_type="register", entity_id=reg_id,
                  summary=f"{R.label(reg)}: копија од Excel при префрлањето")
    return Response(bytes(data["content"]), mimetype=f["mime_type"],
                    headers={"Content-Disposition": f"attachment; filename=register-{reg_id}-source.xlsx; "
                                                    f"filename*=UTF-8''{quote(name[:120])}"})
