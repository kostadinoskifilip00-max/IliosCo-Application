"""ФАЗА 9: GlobalG.A.P. модул (точка 12)."""
from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from .. import doccontrol as D
from .. import gg, security, timefmt
from .. import registers as R

bp = Blueprint("globalgap", __name__, url_prefix="/globalgap")


@bp.route("/")
@security.require("globalgap")
def index():
    rec = gg.records()
    error, season, cur, crops, kpis, found = None, None, None, [], None, []
    try:
        cur = gg.season_of(timefmt.today())
        raw = request.args.get("season") or ""
        season = int(raw) if raw.isascii() and raw.isdigit() and 2000 <= int(raw) <= 2100 else cur
        crops, found = gg.crops(rec), gg.controls(rec)
        kpis = gg.kpis(rec, season, found)
        # Наодите поединечно ги гледа само Quality Manager (одговор 7: право „Одобрување“); другите само KPI.
        if not security.can("globalgap", "approve"):
            found = []
    except R.Err as exc:
        error = str(exc)
    return render_template("globalgap/index.html", rec=rec, error=error, season=season, crops=crops, kpis=kpis,
                           found=found, plots=gg.plots(), cps=gg.control_points(rec),
                           seasons=sorted({c["season"] for c in crops} | ({season, cur, cur - 1} if cur else set()), reverse=True))


@bp.post("/plots")
@security.require("globalgap", "create")
def add_plot():
    try:
        gg.add_plot(request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Парцелата е додадена.", "success")
    return redirect(url_for("globalgap.index") + "#parceli")


@bp.post("/plots/<int:plot_id>/toggle")
@security.require("globalgap", "edit")
def toggle_plot(plot_id: int):
    try:
        gg.toggle_plot(plot_id, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    return redirect(url_for("globalgap.index") + "#parceli")
