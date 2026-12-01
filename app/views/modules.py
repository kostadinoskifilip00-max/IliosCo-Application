"""Модули што уште не се изградени: страница што јасно кажува дека не постојат."""
from __future__ import annotations

from flask import Blueprint, abort, redirect, render_template, url_for

from .. import security
from ..catalog import MODULES_BY_CODE

bp = Blueprint("modules", __name__, url_prefix="/m")


@bp.route("/<code>")
@security.login_required
def placeholder(code: str):
    module = MODULES_BY_CODE.get(code)
    if module is None:
        abort(404)
    if module.available and module.endpoint:
        return redirect(url_for(module.endpoint))
    if not security.can(code, "read"):
        abort(403)
    return render_template("module_placeholder.html", module=module)
