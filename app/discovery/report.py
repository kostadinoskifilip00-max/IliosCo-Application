"""Состави го интеграцискиот извештај (точка 3) од снимката во базата."""
from __future__ import annotations

from collections import defaultdict

from .. import db
from . import analysis as A
from .engine import FINDING_CATEGORIES, MATCH_LABELS, SOURCE_LABELS

SEVERITY_ORDER = "CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END"
SEVERITY_LABELS = {"critical": "Критично", "warning": "Внимание", "info": "Информација"}
STATUS_LABELS = {
    "queued": "Во редица",
    "running": "Во тек",
    "completed": "Завршено",
    "failed": "Неуспешно",
    "interrupted": "Прекинато",
}
SHOW_PER_FINDING = 25
TOC = (
    ("dokumenti", "Број и вид", None),
    ("struktura", "Структура", None),
    ("master-mapping", "Master Mapping", "mapping"),
    ("bez-mapiranje", "Без мапирање", "unmapped_document"),
    ("bez-dokument", "Без документ", "mapping_without_document"),
    ("duplikati", "Дупликати", "duplicate"),
    ("neusoglaseni", "Неусогласености", "inconsistency"),
    ("proverka", "За проверка", "needs_review"),
    ("registri", "Регистри и формулари", "register_form"),
    ("avtomatizacii", "Автоматизации", "automation"),
    ("ogranicuvanja", "Ограничувања", "limitation"),
    ("potvrda", "Потврда", None),
)


def load_run(run_id: int) -> dict | None:
    return db.fetch_one(
        """
        SELECT r.*, su.full_name AS started_by_name, au.full_name AS approved_by_name
          FROM discovery_runs r
          LEFT JOIN users su ON su.id = r.started_by
          LEFT JOIN users au ON au.id = r.approved_by
         WHERE r.id = %s
        """,
        (run_id,),
    )


def recent_runs(limit: int = 20) -> list[dict]:
    return db.fetch_all(
        """
        SELECT r.id, r.status, r.created_at, r.started_at, r.finished_at, r.root_folder_name, r.stats,
               r.approved_at, r.error, u.full_name AS started_by_name, au.full_name AS approved_by_name
          FROM discovery_runs r
          LEFT JOIN users u ON u.id = r.started_by
          LEFT JOIN users au ON au.id = r.approved_by
         ORDER BY r.id DESC
         LIMIT %s
        """,
        (limit,),
    )


def latest_completed() -> dict | None:
    return db.fetch_one("SELECT * FROM discovery_runs WHERE status = 'completed' ORDER BY id DESC LIMIT 1")


def latest_approved() -> dict | None:
    return db.fetch_one("SELECT * FROM discovery_runs WHERE approved_at IS NOT NULL ORDER BY approved_at DESC LIMIT 1")


def folder_tree(run_id: int, max_depth: int = 4) -> list[dict]:
    folders = db.fetch_all(
        "SELECT drive_file_id, parent_drive_id, name, path, depth, error, web_view_link "
        "FROM discovery_items WHERE run_id = %s AND kind = 'folder' ORDER BY path",
        (run_id,),
    )
    direct = {r["parent_drive_id"]: r["n"] for r in db.fetch_all(
        "SELECT parent_drive_id, count(*) AS n FROM discovery_items "
        "WHERE run_id = %s AND kind NOT IN ('folder', 'shortcut') GROUP BY parent_drive_id",
        (run_id,),
    )}
    children = defaultdict(list)
    for f in folders:
        children[f["parent_drive_id"]].append(f["drive_file_id"])
    total: dict[str, int] = {}

    def count(fid: str) -> int:
        if fid in total:
            return total[fid]
        total[fid] = -1  # заштита од циклус
        n = direct.get(fid, 0) + sum(max(count(c), 0) for c in children.get(fid, []))
        total[fid] = n
        return n

    out = []
    for f in folders:
        out.append({**f, "direct_files": direct.get(f["drive_file_id"], 0), "total_files": count(f["drive_file_id"]),
                    "subfolders": len(children.get(f["drive_file_id"], []))})
    return [f for f in out if f["depth"] <= max_depth] if max_depth is not None else out


def build(run_id: int, show_per_finding: int = SHOW_PER_FINDING) -> dict | None:
    run = load_run(run_id)
    if not run:
        return None
    findings = db.fetch_all(
        f"SELECT * FROM discovery_findings WHERE run_id = %s ORDER BY {SEVERITY_ORDER}, id",
        (run_id,),
    )
    file_ids: set[str] = set()
    row_ids: set[int] = set()
    for f in findings:
        file_ids.update(f["drive_file_ids"][:show_per_finding])
        row_ids.update(f["mapping_row_ids"][:show_per_finding])
    items = {}
    if file_ids:
        for it in db.fetch_all(
            "SELECT drive_file_id, name, path, kind, category, web_view_link, extracted_code, modified_at, error "
            "FROM discovery_items WHERE run_id = %s AND drive_file_id = ANY(%s)",
            (run_id, sorted(file_ids)),
        ):
            items[it["drive_file_id"]] = it
    rows = {}
    if row_ids:
        for r in db.fetch_all(
            "SELECT * FROM discovery_mapping_rows WHERE run_id = %s AND id = ANY(%s)",
            (run_id, sorted(row_ids)),
        ):
            rows[r["id"]] = r
    sections = []
    by_cat = defaultdict(list)
    for f in findings:
        f["files"] = [items[i] for i in f["drive_file_ids"][:show_per_finding] if i in items]
        f["more_files"] = max(len(f["drive_file_ids"]) - show_per_finding, 0)
        f["rows"] = [rows[i] for i in f["mapping_row_ids"][:show_per_finding] if i in rows]
        f["more_rows"] = max(len(f["mapping_row_ids"]) - show_per_finding, 0)
        by_cat[f["category"]].append(f)
    for code, title in FINDING_CATEGORIES.items():
        sections.append({"code": code, "title": title, "findings": by_cat.get(code, [])})

    toc = []
    for anchor, label, code in TOC:
        fs = by_cat.get(code, []) if code else []
        worst = ("crit" if any(f["severity"] == "critical" for f in fs)
                 else "warn" if any(f["severity"] == "warning" for f in fs) else "")
        toc.append({"anchor": anchor, "label": label, "count": len(fs) if code else None, "worst": worst})

    profiled = db.fetch_all(
        "SELECT drive_file_id, name, path, kind, category, web_view_link, profile, error FROM discovery_items "
        "WHERE run_id = %s AND (profile IS NOT NULL OR (error IS NOT NULL AND kind IN ('gsheet', 'excel'))) "
        "ORDER BY category, path LIMIT 300",
        (run_id,),
    )
    stats = run["stats"] or {}
    mapping = stats.get("mapping") or {}
    match = mapping.get("match") or {}
    mapped_total = sum(match.get(k, 0) for k in ("link", "code", "title"))
    # Извештаите пред две мапи имаат само „mapping“ (IFS).
    mappings = [{"source": src, "label": SOURCE_LABELS.get(src, src), **info,
                 "match_rows": [{"status": k, "label": MATCH_LABELS.get(k, k), "count": n}
                                for k in MATCH_LABELS if (n := (info.get("match") or {}).get(k))]}
                for src, info in (stats.get("mappings") or {"ifs": mapping}).items()]
    return {
        "run": run,
        "stats": stats,
        "mapping": mapping,
        "mappings": mappings,
        "mapped_total": mapped_total,
        "kinds": sorted(((A.KIND_LABELS.get(k, k), n) for k, n in (stats.get("by_kind") or {}).items()
                         if k != "folder"),
                        key=lambda kv: -kv[1]),
        "categories": sorted(((A.CATEGORY_LABELS.get(k, k), n) for k, n in (stats.get("by_category") or {}).items()),
                             key=lambda kv: -kv[1]),
        "sections": sections,
        "toc": toc,
        "tree": folder_tree(run_id),
        "profiled": profiled,
        "critical": sum(1 for f in findings if f["severity"] == "critical"),
        "warnings": sum(1 for f in findings if f["severity"] == "warning"),
    }
