from __future__ import annotations

from flask import Blueprint

from .. import db

bp = Blueprint("health", __name__)


@bp.route("/healthz")
def healthz():
    """За Render health check: 200 само ако базата одговара."""
    try:
        db.fetch_val("SELECT 1")
    except Exception:  # noqa: BLE001
        return "db error", 503
    return "ok", 200
