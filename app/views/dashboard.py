from __future__ import annotations

from collections import Counter

from flask import Blueprint, current_app, render_template

from .. import db, security, settings_store
from ..catalog import MODULES, PHASE_STATE
from ..discovery import report
from ..discovery.analysis import KIND_LABELS
from ..google import credentials_status
from .activities import daily_plan

bp = Blueprint("dashboard", __name__)


@bp.route("/")
@security.require("dashboard")
def index():
    if security.can("calendar") or security.can("tasks"):
        daily_plan()
    latest = report.latest_completed()
    approved = report.latest_approved()
    running = db.fetch_one(
        "SELECT id, progress, created_at FROM discovery_runs WHERE status IN ('queued', 'running') "
        "ORDER BY id DESC LIMIT 1"
    )
    settings = settings_store.get_all()
    stats = (latest or {}).get("stats") or {}
    # Збир на сите Master Mapping извори (IFS + GlobalG.A.P.); старите извештаи имаат само „mapping“.
    sources = list((stats.get("mappings") or {}).values()) or [stats.get("mapping") or {}]
    match = sum((Counter(m.get("match") or {}) for m in sources), Counter())
    mapping = {**(stats.get("mapping") or {}), "rows": sum(m.get("rows") or 0 for m in sources), "match": dict(match)}
    mapped = sum(match.get(k, 0) for k in ("link", "code", "title"))
    kinds = sorted(((KIND_LABELS.get(k, k), n) for k, n in (stats.get("by_kind") or {}).items() if k != "folder"),
                   key=lambda kv: -kv[1])
    total_rows = mapping["rows"]
    coverage = []
    if total_rows:
        x = 0.0
        for key, label, keys in (
            ("link", "Линк", ("link",)),
            ("code", "Код", ("code",)),
            ("title", "Назив", ("title",)),
            ("ambiguous", "Двосмислено", ("ambiguous",)),
            ("missing", "Без документ", ("not_found", "inaccessible", "outside_root", "no_key")),
        ):
            n = sum(match.get(k, 0) for k in keys)
            if n:
                w = 1000.0 * n / total_rows
                coverage.append({"key": key, "label": label, "n": n, "x": round(x, 2), "w": round(w, 2)})
                x += w
    by_phase: dict[str, list[str]] = {}
    for m in MODULES:
        first = m.phase.split("–")[0].split(" ")[0]
        by_phase.setdefault(first, []).append(m.name)
    phases = [{"phase": p, "modules": by_phase[p], "state": PHASE_STATE.get(p, "planned")}
              for p in sorted(by_phase, key=int)]
    docs = db.fetch_one(
        """SELECT count(*) AS active,
                  count(*) FILTER (WHERE NOT EXISTS (
                      SELECT 1 FROM document_versions v JOIN document_files f ON f.document_version_id = v.id
                       WHERE v.document_id = d.id AND v.status = 'active' AND f.frozen_at IS NOT NULL)) AS unfrozen
             FROM documents d WHERE d.status = 'active'""")
    return render_template(
        "dashboard.html",
        latest=latest,
        approved=approved,
        running=running,
        stats=stats,
        mapping=mapping,
        mapped=mapped,
        kinds=kinds,
        kinds_max=max((n for _k, n in kinds), default=0),
        coverage=coverage,
        root_set=bool(settings.get("drive.root_folder_id")),
        google=credentials_status(current_app.config),
        users_active=db.fetch_val("SELECT count(*) FROM users WHERE is_active"),
        audit_count=db.fetch_val("SELECT count(*) FROM audit_log"),
        phases=phases,
        docs=docs,
        drive_changes=db.fetch_val("SELECT count(*) FROM reconcile_notices WHERE status = 'open'"),
    )
