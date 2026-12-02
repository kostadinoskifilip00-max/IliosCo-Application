"""ФАЗА 7: интерни проверки (план, чек-листи, наоди) и преглед на неусогласености и CAPA."""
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
from .. import audits as AU
from .. import doccontrol as D
from .. import registers as R
from .documents import _client

bp = Blueprint("audits", __name__, url_prefix="/audits")


def _audit(aid: int) -> dict:
    a = AU.get(aid)
    if not a:
        abort(404)
    return a


def _year() -> int:
    y = request.args.get("year") or ""
    return int(y) if y.isascii() and y.isdigit() and 2000 <= int(y) <= 2100 else timefmt.today().year


@bp.route("/")
@security.require("audits")
def index():
    year = _year()
    rows = db.fetch_all("""SELECT a.*, u.full_name AS auditor_name,
                                  (SELECT count(*) FROM audit_findings f WHERE f.audit_id = a.id AND f.status = 'open') AS n_open
                             FROM audits a JOIN users u ON u.id = a.auditor_id WHERE a.year = %s
                            ORDER BY a.planned_month, a.id""", (year,))
    return render_template("audits/index.html", rows=rows, year=year, kinds=AU.KINDS, statuses=AU.STATUSES,
                           standards=R.STANDARDS, findings=AU.findings(open_only=True), today=timefmt.today(),
                           users=db.fetch_all("SELECT id, full_name, email FROM users WHERE is_active ORDER BY full_name"),
                           checklists=db.fetch_all("SELECT id, name FROM audit_checklists WHERE status = 'approved' ORDER BY name"))


@bp.post("/plan")
@security.require("audits", "create")
def plan():
    try:
        aid, warn = AU.plan(request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("audits.index"))
    flash(f"Проверката е планирана.{' Предупредување: ' + warn if warn else ''}", "warning" if warn else "success")
    return redirect(url_for("audits.detail", aid=aid))


@bp.route("/<int:aid>")
@security.require("audits")
def detail(aid: int):
    a = _audit(aid)
    return render_template("audits/detail.html", a=a, items=AU.items_with_answers(a), findings=AU.findings(aid),
                           kinds=AU.KINDS, results=AU.RESULTS, classes=AU.CLASSES, statuses=AU.STATUSES,
                           standards=R.STANDARDS)


@bp.route("/<int:aid>/report")
@security.require("audits")
def report(aid: int):
    a = _audit(aid)
    return render_template("audits/report.html", a=a, items=AU.items_with_answers(a), findings=AU.findings(aid),
                           kinds=AU.KINDS, results=AU.RESULTS, classes=AU.CLASSES, standards=R.STANDARDS)


@bp.route("/<int:aid>/report.pdf")
@security.require("audits")
def report_pdf(aid: int):
    a = _audit(aid)
    d = pdf.Doc(f"Извештај од {AU.KINDS[a['kind']].lower()}: {a['area']}", g.user)
    done = f"завршена {timefmt.fmt_datetime(a['completed_at'])}" if a["completed_at"] else "НЕ Е ЗАВРШЕНА"
    d.para(f"{R.STANDARDS[a['standard']]} · {a['planned_month']:02d}.{a['year']} · ревизор {a['auditor_name']} · {done}")
    if a["independence_warning"]:
        d.para(f"Независност: {a['independence_warning']}")
    if a["checklist_name"]:
        d.para(f"Чек-листа: {a['checklist_name']}")
    d.para(f"Заклучок: {a['summary'] or '—'}")
    items = AU.items_with_answers(a)
    if items:
        d.table(["Барање", "Одговор", "Забелешка"],
                [[f"{it['code'] or it['seq']} {it['requirement']}",
                  AU.RESULTS.get(it["result"], "без одговор") + (f" ({it['finding']})" if it["finding"] else ""),
                  it["note"] or ""] for it in items], widths=(110, 35, 45))
    d.heading("Наоди")
    fs = AU.findings(aid)
    d.table(["Наод", "Опис", "Класификација", "Одговорно лице", "Рок", "Бр. во регистарот", "Статус"],
            [[f["public_id"], f["description"], AU.CLASSES[f["classification"]], f["responsible"] or "—",
              timefmt.fmt_date(f["due_date"]) if f["due_date"] else "—", f["nc_ref"] or "—",
              "Затворен" if f["status"] == "closed" else "Отворен"] for f in fs] or [["", "Нема наоди.", "", "", "", "", ""]],
            widths=(24, 52, 25, 26, 18, 25, 20), size=7)
    audit.log("audit.report_exported", entity_type="audit", entity_id=aid, summary=f"Извештај во PDF: {a['area']}")
    return pdf.response(d, f"izvestaj-{aid}", f"Извештај {a['area']}")


def _act(fn, ok: str, back: str):
    try:
        fn()
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(ok, "success")
    return redirect(back)


@bp.post("/<int:aid>/answers")
@security.require("audits", "edit")
def answers(aid: int):
    _audit(aid)
    return _act(lambda: AU.save_answers(aid, request.form, g.user), "Одговорите се зачувани.",
                url_for("audits.detail", aid=aid))


@bp.post("/<int:aid>/findings")
@security.require("audits", "edit")
def add_finding(aid: int):
    _audit(aid)
    return _act(lambda: AU.add_finding(aid, request.form, g.user), "Наодот е отворен.", url_for("audits.detail", aid=aid))


@bp.post("/<int:aid>/complete")
@security.require("audits", "edit")
def complete(aid: int):
    _audit(aid)
    return _act(lambda: AU.complete(aid, request.form.get("summary"), g.user), "Проверката е завршена.",
                url_for("audits.detail", aid=aid))


@bp.route("/findings/<int:fid>", methods=["GET", "POST"])
@security.require("audits")
def finding(fid: int):
    f = db.fetch_one("""SELECT f.*, a.area, a.standard, a.id AS aid FROM audit_findings f JOIN audits a ON a.id = f.audit_id
                         WHERE f.id = %s""", (fid,))
    if not f:
        abort(404)
    if request.method == "POST":
        if not security.can("audits", "edit"):
            abort(403)
        return _act(lambda: AU.update_finding(fid, request.form, g.user), "Наодот е зачуван.",
                    url_for("audits.finding", fid=fid))
    return render_template("audits/finding.html", f=f, classes=AU.CLASSES, standards=R.STANDARDS)


@bp.post("/findings/<int:fid>/close")
@security.require("audits", "approve")
def close_finding(fid: int):
    return _act(lambda: AU.submit_closure(fid, request.form, request.files.get("document_file"), g.user),
                "Затворањето е поднесено. Наодот се затвора кога раководството ќе го одобри.",
                url_for("audits.finding", fid=fid))


@bp.post("/findings/<int:fid>/decide")
@security.require("capa", "approve")
def decide_closure(fid: int):
    approve = request.form.get("decision") == "approve"
    return _act(lambda: AU.decide_closure(fid, approve, request.form.get("note"), g.user),
                "Наодот е затворен." if approve else "Затворањето е вратено.", url_for("audits.finding", fid=fid))


@bp.route("/findings/<int:fid>/document")
@security.require("audits")
def finding_document(fid: int):
    f = db.fetch_one("SELECT close_document_sha256, close_document_name FROM audit_findings WHERE id = %s", (fid,))
    sf = D.stored_file(f["close_document_sha256"]) if f and f["close_document_sha256"] else None
    if not sf:
        abort(404)
    name = (f["close_document_name"] or "dokument").replace('"', "").replace("/", "-")[:120]
    ascii_name = name.encode("ascii", "ignore").decode() or "dokument"
    return Response(bytes(sf["content"]), mimetype=sf["mime_type"], headers={
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"})


@bp.route("/checklists", methods=["GET", "POST"])
@security.require("audits")
def checklists():
    if request.method == "POST":
        if not security.can("audits", "edit"):
            abort(403)
        try:
            cid = AU.create_checklist(request.form, g.user, _client())
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash("Чек-листата е внесена како нацрт. Прегледајте ја и одобрете ја.", "success")
            return redirect(url_for("audits.checklist", cid=cid))
    rows = db.fetch_all("""SELECT c.*, (SELECT count(*) FROM audit_checklist_items i WHERE i.checklist_id = c.id) AS n,
                                  (SELECT count(*) FROM audit_checklist_items i WHERE i.checklist_id = c.id
                                     AND i.problem IS NOT NULL) AS n_problems
                             FROM audit_checklists c ORDER BY c.standard, c.name""")
    return render_template("audits/checklists.html", rows=rows, form=request.form, standards=R.STANDARDS)


@bp.route("/checklists/<int:cid>")
@security.require("audits")
def checklist(cid: int):
    c = db.fetch_one("SELECT * FROM audit_checklists WHERE id = %s", (cid,))
    if not c:
        abort(404)
    items = db.fetch_all("SELECT * FROM audit_checklist_items WHERE checklist_id = %s ORDER BY seq", (cid,))
    return render_template("audits/checklist.html", c=c, items=items, standards=R.STANDARDS,
                           problems=sum(1 for i in items if i["problem"]))


@bp.post("/checklists/<int:cid>/approve")
@security.require("audits", "approve")
def approve_checklist(cid: int):
    return _act(lambda: AU.approve_checklist(cid, g.user), "Чек-листата е одобрена.", url_for("audits.checklist", cid=cid))


@bp.route("/capa", methods=["GET", "POST"])
@security.require("capa")
def capa():
    can_r = security.can("registers_restricted")
    if request.method == "POST":
        if not security.can("capa", "edit"):
            abort(403)
        AU.set_capa_view([int(x) for x in request.form.getlist("register") if x.isdigit()], g.user, can_r)
        flash("Изборот на регистри е зачуван.", "success")
        return redirect(url_for("audits.capa"))
    regs = AU.capa_registers(can_r)
    return render_template("audits/capa.html", regs=regs, rows=AU.open_rows([r["id"] for r in regs]),
                           findings=AU.findings(open_only=True), standards=R.STANDARDS, classes=AU.CLASSES,
                           today=timefmt.today(), all_regs=R.visible_registers(can_r))
