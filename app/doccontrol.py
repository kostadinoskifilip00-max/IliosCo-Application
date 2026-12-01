"""ФАЗА 2: контрола на документи.

Стабилен Document ID, верзии со одобрување, замрзнати копии и Архива А.
Оригиналите остануваат во Google Drive и апликацијата само ги чита.
Преземањето од Master Mapping е дозволено само од потврден Discovery извештај.

Замрзнатата копија мора да е навистина од својата верзија. Затоа копија не се
зачувува кога истата датотека во Drive веќе е изменета за подоцнежна верзија,
ниту за заменета верзија чија датотека е изменета откако е поврзана.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import time

import psycopg

from . import audit, db, timefmt
from .discovery import analysis as A
from .discovery.mapping import is_inactive_status
from .google import GoogleApiError, valid_id
from .google.client import FOLDER_MIME

PDF = "application/pdf"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
MAX_STORED = 25 * 1024 * 1024          # граница на табелата stored_files
EXPORT_LIMIT = 10 * 1024 * 1024        # Google извезува до 10 MB
FREEZE_BATCH = 25
FREEZE_BUDGET_S = 45.0                 # под 120 s на gunicorn
GOOGLE_EXPORTS = {
    "application/vnd.google-apps.document":
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.google-apps.spreadsheet":
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.google-apps.presentation":
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
EXTENSIONS = {
    PDF: "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "image/jpeg": "jpg",
    "image/png": "png",
    "text/plain": "txt",
    "text/csv": "csv",
}

VERSION_STATUS = {
    "draft": ("Нацрт", "plain"),
    "in_approval": ("Чека одобрување", "run"),
    "approved": ("Одобрена", "ok"),
    "active": ("Во сила", "ok"),
    "superseded": ("Заменета", "plain"),
    "withdrawn": ("Повлечена", "crit"),
    "cancelled": ("Откажана", "plain"),
}
CHANGE_TYPES = {
    "initial": "Почетна верзија",
    "content": "Промена на содржина",
    "formal_revision": "Формална ревизија",
    "replacement": "Замена со нова датотека",
}
STANDARDS = {"ifs": "IFS Food v8", "globalgap": "GlobalG.A.P.", "both": "IFS и GlobalG.A.P."}
IMPORT_STATES = {
    "ready": "Спремно",
    "imported": "Веќе преземено",
    "inactive": "Неактивен во Master Mapping",
    "no_file": "Нема сигурна датотека",
    "duplicate_code": "Кодот веќе постои",
    "duplicate_row": "Кодот се повторува во Master Mapping",
    "duplicate_file": "Датотеката е во друг ред или документ",
}
_MATCH_RANK = {"link": 0, "code": 1, "title": 2}
MATCH_SHORT = {
    "link": "Линк",
    "code": "Код",
    "title": "Назив",
    "ambiguous": "Двосмислено",
    "outside_root": "Надвор од коренот",
    "inaccessible": "Без пристап",
    "not_found": "Не е најдено",
    "no_key": "Без код и назив",
}
TABS = {
    "all": "Сите",
    "pending": "Чекаат одобрување",
    "review": "За преглед",
    "unfrozen": "Без копија",
    "withdrawn": "Повлечени",
}


class DocError(Exception):
    """Грешка што корисникот ја гледа (на македонски)."""


CHANGED_MEANWHILE = "Верзијата е во меѓувреме сменета од друг корисник. Освежете ја страницата."


def _expect_one(rowcount: int) -> None:
    """Промената важи само ако верзијата е сè уште во очекуваниот статус."""
    if rowcount != 1:
        raise DocError(CHANGED_MEANWHILE)


def _google_message(exc: GoogleApiError) -> str:
    if exc.reason == "exportSizeLimitExceeded":
        return "Google не извезува документи поголеми од 10 MB, па копијата не може да се зачува автоматски."
    if exc.reason == "fileNotExportable":
        return "Овој вид Google датотека не може да се извезе."
    return exc.human


_GAP_RE = re.compile(r"GLOBAL|G\.A\.P|\bGAP\b|\bGG\b|ГЛОБАЛ|\bГАП\b")
_IFS_RE = re.compile(r"\bIFS\b|\bИФС\b")


def normalize_standard(text: str | None) -> str | None:
    t = (text or "").upper()
    ifs, gap = bool(_IFS_RE.search(t)), bool(_GAP_RE.search(t))
    if ifs and gap:
        return "both"
    return "ifs" if ifs else ("globalgap" if gap else None)


def _parse_time(value) -> dt.datetime | None:
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return value
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _uid(user) -> int | None:
    return user["id"] if user else None


# ---------------------------------------------------------------- читање
def get_document(doc_id: int) -> dict | None:
    return db.fetch_one("SELECT * FROM documents WHERE id = %s", (doc_id,))


def get_version(version_id: int) -> dict | None:
    return db.fetch_one("SELECT * FROM document_versions WHERE id = %s", (version_id,))


def versions(doc_id: int) -> list[dict]:
    rows = db.fetch_all(
        """SELECT v.*, cu.full_name AS created_name, su.full_name AS submitted_name, au.full_name AS approved_name
             FROM document_versions v
             LEFT JOIN users cu ON cu.id = v.created_by
             LEFT JOIN users su ON su.id = v.submitted_by
             LEFT JOIN users au ON au.id = v.approved_by
            WHERE v.document_id = %s ORDER BY v.id DESC""", (doc_id,))
    files = db.fetch_all(
        """SELECT f.* FROM document_files f JOIN document_versions v ON v.id = f.document_version_id
            WHERE v.document_id = %s ORDER BY f.linked_at""", (doc_id,))
    by_version: dict[int, list[dict]] = {}
    for f in files:
        by_version.setdefault(f["document_version_id"], []).append(f)
    for v in rows:
        v["files"] = by_version.get(v["id"], [])
        v["status_label"], v["status_class"] = VERSION_STATUS[v["status"]]
        v["change_label"] = CHANGE_TYPES[v["change_type"]]
        v["needs_copy"] = any(f["frozen_at"] is None for f in v["files"])
    return rows


def provenance(doc_id: int) -> dict | None:
    return db.fetch_one("SELECT * FROM master_mapping_entries WHERE document_id = %s", (doc_id,))


_LIST_SQL = """
SELECT d.*, av.id AS active_version_id, av.version_label AS active_label, av.review_due, av.effective_from,
       pv.status AS pending_status, pv.version_label AS pending_label,
       f.web_view_link, f.frozen_at, f.freeze_error
  FROM documents d
  LEFT JOIN document_versions av ON av.document_id = d.id AND av.status = 'active'
  LEFT JOIN LATERAL (SELECT status, version_label FROM document_versions
                      WHERE document_id = d.id AND status IN ('draft', 'in_approval')
                      ORDER BY id DESC LIMIT 1) pv ON true
  LEFT JOIN LATERAL (SELECT web_view_link, frozen_at, freeze_error FROM document_files
                      WHERE document_version_id = av.id ORDER BY linked_at DESC LIMIT 1) f ON true
"""

_TAB_WHERE = {
    "all": "d.status = 'active'",
    "pending": "d.status = 'active' AND pv.status = 'in_approval'",
    "review": "d.status = 'active' AND av.review_due <= %(soon)s",
    "unfrozen": "d.status = 'active' AND av.id IS NOT NULL AND f.frozen_at IS NULL",
    "withdrawn": "d.status = 'withdrawn'",
}


def list_documents(tab: str = "all", q: str = "") -> tuple[list[dict], dict[str, int]]:
    tab = tab if tab in _TAB_WHERE else "all"
    q = q.strip()
    params = {"soon": timefmt.today() + dt.timedelta(days=30), "q": f"%{q}%"}
    counts = {key: db.fetch_val(f"SELECT count(*) FROM ({_LIST_SQL} WHERE {where}) x", params) or 0
              for key, where in _TAB_WHERE.items()}
    search = " AND (d.original_code ILIKE %(q)s OR d.title ILIKE %(q)s OR d.public_id ILIKE %(q)s)" if q else ""
    rows = db.fetch_all(f"{_LIST_SQL} WHERE {_TAB_WHERE[tab]}{search} "
                        "ORDER BY d.original_code NULLS LAST, d.title LIMIT 500", params)
    return rows, counts


def master_mapping_rows() -> list[dict]:
    return db.fetch_all("SELECT * FROM v_master_mapping ORDER BY original_code NULLS LAST, title")


def archive_rows(q: str = "") -> list[dict]:
    q = q.strip()
    if q:
        return db.fetch_all(
            "SELECT * FROM v_archive_superseded WHERE original_code ILIKE %s OR title ILIKE %s OR public_id ILIKE %s "
            "ORDER BY effective_to DESC NULLS LAST, document_version_id DESC", (f"%{q}%",) * 3)
    return db.fetch_all("SELECT * FROM v_archive_superseded "
                        "ORDER BY effective_to DESC NULLS LAST, document_version_id DESC LIMIT 500")


# ---------------------------------------------------------------- преземање од Discovery
def latest_approved_run() -> dict | None:
    return db.fetch_one("SELECT * FROM discovery_runs WHERE approved_at IS NOT NULL "
                        "ORDER BY approved_at DESC LIMIT 1")


def import_candidates(run_id: int) -> list[dict]:
    rows = db.fetch_all(
        """SELECT r.*, i.name AS file_name, i.path AS file_path, i.mime_type, i.md5, i.web_view_link,
                  i.head_revision_id, i.modified_at AS file_modified_at
             FROM discovery_mapping_rows r
             LEFT JOIN discovery_items i ON i.run_id = r.run_id AND i.drive_file_id = r.matched_drive_file_id
            WHERE r.run_id = %s ORDER BY r.source, r.sheet_title, r.row_number""", (run_id,))
    imported = {f"{e['source']}:{e['sheet_title']}#{e['sheet_row']}" for e in db.fetch_all(
        "SELECT source, sheet_title, sheet_row FROM master_mapping_entries WHERE discovery_run_id = %s", (run_id,))}
    active_codes = {r["code"] for r in db.fetch_all(
        "SELECT upper(original_code) AS code FROM documents WHERE status = 'active' AND original_code IS NOT NULL")}
    files_in_use = {r["drive_file_id"] for r in db.fetch_all(
        """SELECT f.drive_file_id FROM document_files f
             JOIN document_versions v ON v.id = f.document_version_id AND v.status IN ('active', 'draft', 'in_approval')
             JOIN documents d ON d.id = v.document_id AND d.status = 'active'""")}
    out = []
    for r in rows:
        c = dict(r)
        c["key"] = f"{r['source']}:{r['sheet_title']}#{r['row_number']}"
        if c["key"] in imported:
            state = "imported"
        elif is_inactive_status(r["status"]):
            state = "inactive"
        elif not r["matched_drive_file_id"] or not r["file_name"]:
            state = "no_file"
        elif r["code"] and r["code"].strip().upper() in active_codes:
            state = "duplicate_code"
        elif r["matched_drive_file_id"] in files_in_use:
            state = "duplicate_file"
        else:
            state = "ready"
        c["state"] = state
        c["match_label"] = MATCH_SHORT.get(r["match_status"], r["match_status"])
        out.append(c)
    # Ист код или иста датотека во повеќе редови: избор е само најсигурно поврзаниот ред.
    # Ист документ во двете листи (IFS и GlobalG.A.P.): еден документ за двата стандарди, по редот од IFS.
    for field, dup_state in (("code", "duplicate_row"), ("matched_drive_file_id", "duplicate_file")):
        best: dict[str, tuple] = {}
        sources: dict[str, set] = {}
        for c in out:
            key = (c[field] or "").strip().upper()
            if c["state"] != "ready" or not key:
                continue
            sources.setdefault(key, set()).add(c["source"])
            rank = (_MATCH_RANK.get(c["match_status"], 9), c["source"] != "ifs", c["sheet_title"], c["row_number"])
            if key not in best or rank < best[key][0]:
                best[key] = (rank, c)
        for c in out:
            key = (c[field] or "").strip().upper()
            if c["state"] == "ready" and key and best[key][1] is not c:
                c["state"] = dup_state
            elif c["state"] == "ready" and key and len(sources[key]) > 1:
                c["both_sources"] = True
    for c in out:
        c["state_label"] = IMPORT_STATES[c["state"]]
        c["preselect"] = c["state"] == "ready" and c["match_status"] in ("link", "code")
    return out


def import_rows(run_id: int, keys: list[str], user) -> list[dict]:
    """Ги презема избраните редови како документи со верзија во сила."""
    run = db.fetch_one("SELECT * FROM discovery_runs WHERE id = %s", (run_id,))
    if not run or run["approved_at"] is None:
        raise DocError("Преземањето е дозволено само од потврден интеграциски извештај.")
    cands = {c["key"]: c for c in import_candidates(run_id)}
    chosen = [cands[k] for k in dict.fromkeys(keys) if k in cands and cands[k]["state"] == "ready"]
    if not chosen:
        raise DocError("Не е избран ниту еден ред што може да се преземе.")
    seen: dict[str, int] = {}
    for c in chosen:
        code = (c["code"] or "").strip().upper()
        if code and code in seen:
            raise DocError(f"Кодот {c['code'].strip()} е избран двапати (редови {seen[code]} и {c['row_number']}). "
                           "Изберете само еден од нив.")
        if code:
            seen[code] = c["row_number"]
    today = timefmt.today()
    created = []
    try:
        with db.tx():
            for c in chosen:
                doc = db.fetch_one(
                    "INSERT INTO documents (original_code, title, doc_type, standard, created_by) "
                    "VALUES (%s, %s, %s, %s, %s) RETURNING id, public_id",
                    ((c["code"] or "").strip() or None, (c["title"] or c["file_name"]).strip(),
                     (c["doc_type"] or "").strip() or None,
                     "both" if c.get("both_sources") else normalize_standard(c["standard"]) or c["source"],
                     _uid(user)))
                label = (c["version"] or "").strip() or "без ознака"
                note = f"Преземено од Master Mapping ({c['sheet_title']}, ред {c['row_number']}), Discovery бр. {run_id}."
                vid = db.fetch_val(
                    """INSERT INTO document_versions (document_id, version_label, status, change_type, change_summary,
                           approved_on, approved_by, effective_from, review_due, created_by)
                       VALUES (%s, %s, 'active', 'initial', %s, %s, %s, %s,
                               (%s::date + make_interval(months => 12))::date, %s) RETURNING id""",
                    (doc["id"], label, note, today, _uid(user), today, today, _uid(user)))
                db.execute(
                    """INSERT INTO document_files (document_version_id, drive_file_id, file_name, mime_type,
                           drive_revision_id, md5, drive_modified_at, web_view_link, path_snapshot)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (vid, c["matched_drive_file_id"], c["file_name"], c["mime_type"], c["head_revision_id"],
                     c["md5"], c["file_modified_at"], c["web_view_link"], c["file_path"]))
                db.execute(
                    """INSERT INTO master_mapping_entries (document_id, discovery_run_id, source, sheet_title,
                           sheet_row, match_status, confirmed_by) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (doc["id"], run_id, c["source"], c["sheet_title"], c["row_number"], c["match_status"],
                     _uid(user)))
                audit.log("document.imported", entity_type="document", entity_id=doc["id"],
                          summary=" ".join(x for x in (doc["public_id"], (c["code"] or "").strip(),
                                                       (c["title"] or "").strip()) if x),
                          after={"source": c["source"], "sheet": c["sheet_title"], "row": c["row_number"],
                                 "run": run_id,
                                 "drive_file_id": c["matched_drive_file_id"], "version": label})
                created.append({"id": doc["id"], "public_id": doc["public_id"]})
    except psycopg.errors.UniqueViolation as exc:
        raise DocError("Некој од редовите веќе е преземен или кодот веќе постои. Отворете ја страницата повторно.") \
            from exc
    return created


# ---------------------------------------------------------------- нов документ и нова верзија
def _drive_file(client, drive_ref: str) -> dict:
    file_id = A.parse_drive_id(drive_ref)
    if not file_id or not valid_id(file_id):
        raise DocError("Внесете линк или ID на датотека од Google Drive.")
    try:
        meta = client.get_file(file_id)
        if meta.get("mimeType") == SHORTCUT_MIME and (meta.get("shortcutDetails") or {}).get("targetId"):
            meta = client.get_file(meta["shortcutDetails"]["targetId"])
    except GoogleApiError as exc:
        raise DocError(_google_message(exc)) from exc
    if meta.get("trashed"):
        raise DocError("Датотеката е во корпата на Drive.")
    if meta.get("mimeType") == FOLDER_MIME:
        raise DocError("Тоа е фолдер. Внесете линк до датотека.")
    return meta


def _insert_file(version_id: int, meta: dict) -> None:
    db.execute(
        """INSERT INTO document_files (document_version_id, drive_file_id, file_name, mime_type,
               drive_revision_id, md5, drive_modified_at, web_view_link)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (version_id, meta["id"], meta.get("name"), meta.get("mimeType"), meta.get("headRevisionId"),
         meta.get("md5Checksum"), _parse_time(meta.get("modifiedTime")), meta.get("webViewLink")))


def create_document(form, user, client) -> int:
    title = (form.get("title") or "").strip()
    if not title:
        raise DocError("Внесете назив на документот.")
    code = (form.get("code") or "").strip() or None
    if code and db.fetch_val("SELECT 1 FROM documents WHERE status = 'active' AND upper(original_code) = upper(%s)",
                             (code,)):
        raise DocError(f"Веќе постои активен документ со код {code}.")
    meta = _drive_file(client, form.get("drive") or "")
    label = (form.get("version_label") or "").strip() or "01"
    standard = form.get("standard") if form.get("standard") in STANDARDS else None
    try:
        with db.tx():
            doc = db.fetch_one(
                "INSERT INTO documents (original_code, title, doc_type, standard, created_by) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id, public_id",
                (code, title, (form.get("doc_type") or "").strip() or None, standard, _uid(user)))
            vid = db.fetch_val(
                "INSERT INTO document_versions (document_id, version_label, change_type, change_summary, created_by) "
                "VALUES (%s, %s, 'initial', %s, %s) RETURNING id",
                (doc["id"], label, (form.get("summary") or "").strip() or None, _uid(user)))
            _insert_file(vid, meta)
            audit.log("document.created", entity_type="document", entity_id=doc["id"],
                      summary=" ".join(x for x in (doc["public_id"], code, title) if x),
                      after={"version": label, "drive_file_id": meta["id"]})
    except psycopg.errors.UniqueViolation as exc:
        raise DocError(f"Веќе постои активен документ со код {code}.") from exc
    return doc["id"]


def add_version(doc_id: int, form, user, client) -> dict:
    """Нова верзија како нацрт. Ако е во истата датотека како верзијата во сила,
    веднаш се зачувува копија од сегашната содржина, пред да се уредува."""
    doc = get_document(doc_id)
    if not doc or doc["status"] != "active":
        raise DocError("Документот не постои или е повлечен.")
    open_v = db.fetch_one("SELECT version_label FROM document_versions "
                          "WHERE document_id = %s AND status IN ('draft', 'in_approval')", (doc_id,))
    if open_v:
        raise DocError(f"Верзија {open_v['version_label']} е веќе во подготовка. Завршете ја или откажете ја прво.")
    label = (form.get("version_label") or "").strip()
    if not label:
        raise DocError("Внесете ознака на верзијата, на пр. 03.")
    change_type = form.get("change_type")
    if change_type not in ("content", "formal_revision", "replacement"):
        change_type = "content"
    meta = _drive_file(client, form.get("drive") or "")
    try:
        with db.tx():
            vid = db.fetch_val(
                "INSERT INTO document_versions (document_id, version_label, change_type, change_summary, created_by) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (doc_id, label, change_type, (form.get("summary") or "").strip() or None, _uid(user)))
            _insert_file(vid, meta)
            audit.log("document.version_created", entity_type="document_version", entity_id=vid,
                      summary=f"{doc['public_id']} верзија {label} ({CHANGE_TYPES[change_type].lower()})",
                      after={"drive_file_id": meta["id"], "document_id": doc_id})
    except psycopg.errors.UniqueViolation as exc:
        open_v = db.fetch_val("SELECT version_label FROM document_versions "
                              "WHERE document_id = %s AND status IN ('draft', 'in_approval')", (doc_id,))
        if open_v:
            raise DocError(f"Верзија {open_v} е веќе во подготовка. Завршете ја или откажете ја прво.") from exc
        raise DocError(f"Верзија со ознака {label} веќе постои за овој документ.") from exc
    result = {"id": vid, "same_file": False, "copy_errors": [], "copied": 0}
    active = db.fetch_one(
        """SELECT v.id, v.version_label FROM document_versions v JOIN document_files f ON f.document_version_id = v.id
            WHERE v.document_id = %s AND v.status = 'active' AND f.drive_file_id = %s""", (doc_id, meta["id"]))
    if active:
        result["same_file"] = True
        result["active_label"] = active["version_label"]
        pending = db.fetch_val("SELECT count(*) FROM document_files WHERE document_version_id = %s "
                               "AND frozen_at IS NULL", (active["id"],))
        result["copy_errors"] = freeze_version(active["id"], user, client)
        result["copied"] = pending - len(result["copy_errors"])
    return result


# ---------------------------------------------------------------- одобрување
def _version_for(version_id: int, *statuses: str) -> dict:
    v = get_version(version_id)
    if not v:
        raise DocError("Верзијата не постои.")
    if statuses and v["status"] not in statuses:
        raise DocError(f"Верзијата е во статус „{VERSION_STATUS[v['status']][0]}“, па ова не е можно.")
    return v


def submit_version(version_id: int, user) -> None:
    v = _version_for(version_id, "draft")
    with db.tx():
        _expect_one(db.execute("UPDATE document_versions SET status = 'in_approval', submitted_at = now(), "
                               "submitted_by = %s WHERE id = %s AND status = 'draft'", (_uid(user), version_id)))
        audit.log("document.version_submitted", entity_type="document_version", entity_id=version_id,
                  summary=f"Верзија {v['version_label']} поднесена на одобрување")


def return_version(version_id: int, comment: str | None, user) -> None:
    comment = (comment or "").strip()
    if not comment:
        raise DocError("Напишете што треба да се смени.")
    v = _version_for(version_id, "in_approval")
    with db.tx():
        _expect_one(db.execute("UPDATE document_versions SET status = 'draft', review_comment = %s "
                               "WHERE id = %s AND status = 'in_approval'", (comment, version_id)))
        audit.log("document.version_returned", entity_type="document_version", entity_id=version_id,
                  summary=f"Верзија {v['version_label']} вратена: {comment}")


def cancel_version(version_id: int, user) -> None:
    v = _version_for(version_id, "draft")
    with db.tx():
        _expect_one(db.execute("UPDATE document_versions SET status = 'cancelled' WHERE id = %s AND status = 'draft'",
                               (version_id,)))
        audit.log("document.version_cancelled", entity_type="document_version", entity_id=version_id,
                  summary=f"Верзија {v['version_label']} откажана")


def approve_version(version_id: int, user, client) -> dict:
    """Одобрува и става во сила. Претходната верзија во сила оди во Архива А.
    Копиите се зачувуваат веднаш по одобрувањето: тоа е содржината што е одобрена."""
    v = _version_for(version_id, "in_approval")
    today = timefmt.today()
    with db.tx():
        _expect_one(db.execute("UPDATE document_versions SET status = 'approved', approved_by = %s, approved_on = %s "
                               "WHERE id = %s AND status = 'in_approval'", (_uid(user), today, version_id)))
        old_id = db.fetch_val("SELECT activate_document_version(%s, %s)", (version_id, today))
        summary = f"Верзија {v['version_label']} одобрена и во сила од {timefmt.fmt_date(today)}"
        old_label = None
        if old_id:
            old_label = db.fetch_val("SELECT version_label FROM document_versions WHERE id = %s", (old_id,))
            summary += f"; верзија {old_label} е заменета и оди во Архива А"
        audit.log("document.version_activated", entity_type="document_version", entity_id=version_id,
                  summary=summary, after={"superseded_version_id": old_id})
    result = {"old_id": old_id, "old_label": old_label, "copy_errors": [], "old_copy_errors": []}
    if client is not None:
        result["copy_errors"] = freeze_version(version_id, user, client)
        if old_id:
            result["old_copy_errors"] = freeze_version(old_id, user, client)
    return result


def withdraw_document(doc_id: int, reason: str | None, user, client=None) -> list[str]:
    """Го повлекува документот. Пред тоа се зачувува копија од верзијата во сила."""
    reason = (reason or "").strip()
    if not reason:
        raise DocError("Наведете причина за повлекување.")
    doc = get_document(doc_id)
    if not doc or doc["status"] != "active":
        raise DocError("Документот не постои или е веќе повлечен.")
    if db.fetch_val("SELECT 1 FROM document_versions WHERE document_id = %s AND status = 'in_approval'", (doc_id,)):
        raise DocError("Една верзија чека одобрување. Прво вратете ја или одобрете ја.")
    errors: list[str] = []
    active_id = db.fetch_val("SELECT id FROM document_versions WHERE document_id = %s AND status = 'active'",
                             (doc_id,))
    if active_id and client is not None:
        errors = freeze_version(active_id, user, client)
    today = timefmt.today()
    with db.tx():
        db.execute("UPDATE document_versions SET status = 'withdrawn', "
                   "effective_to = GREATEST(effective_from, %s::date) WHERE document_id = %s AND status = 'active'",
                   (today, doc_id))
        db.execute("UPDATE document_versions SET status = 'cancelled' WHERE document_id = %s AND status = 'draft'",
                   (doc_id,))
        if db.execute("UPDATE documents SET status = 'withdrawn', withdrawn_reason = %s "
                      "WHERE id = %s AND status = 'active'", (reason, doc_id)) != 1:
            raise DocError("Документот е во меѓувреме повлечен. Освежете ја страницата.")
        audit.log("document.withdrawn", entity_type="document", entity_id=doc_id,
                  summary=f"{doc['public_id']} повлечен: {reason}", after={"reason": reason})
    return errors


# ---------------------------------------------------------------- замрзнати копии
def store_file(data: bytes, mime_type: str, user) -> str:
    if len(data) > MAX_STORED:
        raise DocError("Датотеката е поголема од 25 MB и не може да се зачува.")
    digest = hashlib.sha256(data).hexdigest()
    db.execute("INSERT INTO stored_files (sha256, size_bytes, mime_type, content, created_by) "
               "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING",
               (digest, len(data), mime_type, data, _uid(user)))
    return digest


def _changed_since_linked(f: dict, meta: dict) -> bool | None:
    """Дали содржината во Drive е изменета откако е поврзана со верзијата (None: не може да се утврди)."""
    if f.get("md5") and meta.get("md5Checksum"):
        return f["md5"] != meta["md5Checksum"]
    if f.get("drive_revision_id") and meta.get("headRevisionId"):
        return f["drive_revision_id"] != meta["headRevisionId"]
    modified = _parse_time(meta.get("modifiedTime"))
    if f.get("drive_modified_at") and modified:
        return modified > f["drive_modified_at"]
    return None


def _later_use(version: dict, drive_file_id: str) -> str | None:
    """Ознака на подоцнежна верзија на истиот документ што ја користи истата датотека."""
    return db.fetch_val(
        """SELECT v2.version_label FROM document_files f2
             JOIN document_versions v2 ON v2.id = f2.document_version_id
            WHERE v2.document_id = %s AND v2.id > %s AND v2.status <> 'cancelled' AND f2.drive_file_id = %s
            ORDER BY v2.id LIMIT 1""", (version["document_id"], version["id"], drive_file_id))


def _fetch_copies(meta: dict, client) -> tuple[bytes | None, bytes | None, str]:
    mime = meta.get("mimeType") or ""
    if mime in GOOGLE_EXPORTS:
        pdf = client.export(meta["id"], PDF, EXPORT_LIMIT)
        src_mime = GOOGLE_EXPORTS[mime]
        try:
            src = client.export(meta["id"], src_mime, EXPORT_LIMIT)
        except GoogleApiError:
            src = None                      # PDF копијата е доволен доказ
        return pdf, src, src_mime
    if mime == PDF:
        return client.download(meta["id"], MAX_STORED), None, PDF
    if mime.startswith("application/vnd.google-apps."):
        raise DocError("Овој вид Google датотека не може да се извезе.")
    return None, client.download(meta["id"], MAX_STORED), mime


def _freeze_file(f: dict, user, client) -> str | None:
    """Зачувува копија од една датотека на верзија. Враќа порака за грешка или None."""
    v = get_version(f["document_version_id"])
    later = _later_use(v, f["drive_file_id"])
    try:
        meta = client.get_file(f["drive_file_id"])
        if meta.get("mimeType") == SHORTCUT_MIME and (meta.get("shortcutDetails") or {}).get("targetId"):
            meta = client.get_file(meta["shortcutDetails"]["targetId"])
        changed = _changed_since_linked(f, meta)
        if later and changed is not False:
            raise DocError(f"Истата датотека во Drive е веќе изменета за верзија {later}, "
                           "па нејзината содржина не е од оваа верзија.")
        if v["status"] != "active" and changed:
            raise DocError("Датотеката во Drive е изменета откако е поврзана со оваа верзија.")
        pdf, src, src_mime = _fetch_copies(meta, client)
        with db.tx():
            pdf_sha = store_file(pdf, PDF, user) if pdf is not None else None
            src_sha = store_file(src, src_mime, user) if src is not None else None
            saved = db.execute(
                """UPDATE document_files SET frozen_pdf_sha256 = %s, frozen_source_sha256 = %s, frozen_at = now(),
                       freeze_error = NULL, md5 = COALESCE(%s, md5),
                       drive_revision_id = COALESCE(%s, drive_revision_id),
                       drive_modified_at = COALESCE(%s, drive_modified_at)
                 WHERE id = %s AND frozen_at IS NULL""",
                (pdf_sha, src_sha, meta.get("md5Checksum"), meta.get("headRevisionId"),
                 _parse_time(meta.get("modifiedTime")), f["id"]))
            if saved:
                audit.log("document.frozen", entity_type="document_version", entity_id=v["id"],
                          summary=f"Копија од верзија {v['version_label']}: {f['file_name'] or f['drive_file_id']}",
                          after={"pdf_sha256": pdf_sha, "source_sha256": src_sha,
                                 "drive_file_id": f["drive_file_id"]})
    except (GoogleApiError, DocError) as exc:
        msg = _google_message(exc) if isinstance(exc, GoogleApiError) else str(exc)
        db.execute("UPDATE document_files SET freeze_error = %s WHERE id = %s AND frozen_at IS NULL", (msg, f["id"]))
        return msg
    return None


def freeze_version(version_id: int, user, client) -> list[str]:
    """Зачувува копии за датотеките на верзијата што уште немаат. Враќа листа грешки."""
    errors = []
    for f in db.fetch_all("SELECT * FROM document_files WHERE document_version_id = %s AND frozen_at IS NULL "
                          "ORDER BY id", (version_id,)):
        err = _freeze_file(f, user, client)
        if err:
            errors.append(f"{f['file_name'] or f['drive_file_id']}: {err}")
    return errors


_PENDING_SQL = """FROM document_files f
  JOIN document_versions v ON v.id = f.document_version_id AND v.status = 'active'
  JOIN documents d ON d.id = v.document_id AND d.status = 'active'
 WHERE f.frozen_at IS NULL"""


def freeze_pending(user, client, limit: int = FREEZE_BATCH, budget_s: float = FREEZE_BUDGET_S) -> dict:
    """Копии за верзиите во сила што немаат, по најмногу `limit` во едно кликнување."""
    deadline = time.monotonic() + budget_s
    files = db.fetch_all(f"SELECT f.* {_PENDING_SQL} ORDER BY f.freeze_error NULLS FIRST, f.id LIMIT %s", (limit,))
    done, errors = 0, []
    for f in files:
        if time.monotonic() > deadline:
            break
        err = _freeze_file(f, user, client)
        if err:
            errors.append(f"{f['file_name'] or f['drive_file_id']}: {err}")
        else:
            done += 1
    left = db.fetch_val(f"SELECT count(*) {_PENDING_SQL}") or 0
    failing = db.fetch_val(f"SELECT count(*) {_PENDING_SQL} AND f.freeze_error IS NOT NULL") or 0
    return {"done": done, "errors": errors, "left": left, "failing": failing}


def stored_file(digest: str) -> dict | None:
    return db.fetch_one("SELECT sha256, size_bytes, mime_type, content FROM stored_files WHERE sha256 = %s",
                        (digest,))


def file_extension(mime: str | None) -> str:
    return EXTENSIONS.get(mime or "", "bin")
