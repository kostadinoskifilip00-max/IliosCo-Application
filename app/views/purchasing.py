"""ФАЗА 5А: набавки, прием и добавувачи (само читање од регистрите) + картички на формулари."""
from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from .. import db, security
from .. import purchasing as P
from .. import registers as R
from ..doccontrol import DocError
from ..google import GoogleApiError, GoogleAuthError
from .documents import _client

bp = Blueprint("purchasing", __name__, url_prefix="/purchasing")


def _regs():
    return R.visible_registers(security.can("registers_restricted"))


@bp.route("/")
@security.require("purchasing")
def index():
    return render_template("purchasing/index.html", rep=P.report(), kinds=P.KINDS, registers=_regs(),
                           aliases=db.fetch_all("SELECT * FROM supplier_aliases ORDER BY alias"),
                           days=P.NO_RECEIPT_DAYS)


@bp.post("/registers")
@security.require("purchasing", "edit")
def choose():
    try:
        P.choose_registers(request.form, g.user)
    except DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Регистрите се зачувани.", "success")
    return redirect(url_for("purchasing.index"))


@bp.post("/aliases")
@security.require("purchasing", "edit")
def alias_add():
    try:
        P.add_alias(request.form.get("alias"), request.form.get("supplier"), g.user)
    except DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Алијасот е додаден.", "success")
    return redirect(url_for("purchasing.index"))


@bp.post("/aliases/<int:alias_id>/remove")
@security.require("purchasing", "edit")
def alias_remove(alias_id: int):
    try:
        P.remove_alias(alias_id, g.user)
    except DocError as exc:
        flash(str(exc), "error")
    else:
        flash("Алијасот е отстранет.", "success")
    return redirect(url_for("purchasing.index"))


@bp.route("/suppliers")
@security.require("suppliers")
def suppliers():
    return render_template("purchasing/suppliers.html", rows=list(P.suppliers().values()),
                           reg=P.register_for("suppliers"), warn=P.CERT_WARN_DAYS, statuses=P.approved_statuses())


@bp.post("/suppliers/statuses")
@security.require("suppliers", "edit")
def refresh_statuses():
    try:
        res = P.refresh_statuses(_client(), g.user)
    except (DocError, GoogleAuthError, GoogleApiError) as exc:
        flash(str(getattr(exc, "human", None) or exc), "error")
    else:
        if res["values"]:
            flash(f"Одобрени статуси (паѓачко мени во I3): {', '.join(res['values'])}.", "success")
        else:
            flash("Колоната „Статус“ во I3 нема паѓачко мени: ниеден добавувач не може да се смета за одобрен.",
                  "warning")
    return redirect(url_for("purchasing.suppliers"))


@bp.route("/forms", methods=["GET", "POST"])
@security.require("purchasing")
def forms():
    if request.method == "POST":
        if not security.can("purchasing", "edit"):
            flash("Немате право да ги менувате картичките.", "error")
            return redirect(url_for("purchasing.forms"))
        try:
            P.save_card(request.form, g.user, security.can("registers_restricted"))
        except DocError as exc:
            flash(str(exc), "error")
            return render_template("purchasing/forms.html", rows=P.cards(), form=request.form, fields=P.CARD_FIELDS,
                                   registers=_regs())
        flash("Картичката е зачувана.", "success")
        return redirect(url_for("purchasing.forms"))
    rows = P.cards()
    # Измена: формата се пополнува со постојната картичка, за да не се избришат полињата.
    card = next((c for c in rows if str(c["document_id"]) == request.args.get("doc")), None)
    form = {**{k: card[k] for k in P.CARD_FIELDS}, "document": card["public_id"],
            "governing_document": card["gov_public_id"], "register_id": str(card["register_id"] or "")} if card else {}
    return render_template("purchasing/forms.html", rows=rows, form=form, fields=P.CARD_FIELDS, registers=_regs())
