"""ФАЗА 2: Reconciliation — датотеките на верзиите во сила наспроти Drive.

Само чита од Drive. Секоја датотека се споредува со последната успешна проверка
(или, првиот пат, со состојбата при поврзувањето), па една промена дава едно
известување. Известувањата ги затвора човек, со коментар; ништо не се брише.
"""
from __future__ import annotations

import time

from . import audit, db
from . import doccontrol as D
from .google import GoogleApiError

BATCH = 50
BUDGET_S = 45.0                         # под 120 s на gunicorn, како freeze_pending
KINDS = {
    "content_changed": "Содржината е изменета без нова верзија",
    "moved": "Преименувана или преместена",
    "missing": "Избришана, во корпа или без пристап",
    "unknown": "Не може да се утврди дали е изменета",
}
_NO_ACCESS = {"insufficientFilePermissions", "forbidden", "appNotAuthorizedToFile", "notFound"}

_FILES_SQL = """
SELECT f.*, v.document_id, v.version_label, d.public_id,
       (SELECT max(i.checked_at) FROM reconcile_items i WHERE i.document_file_id = f.id) AS last_checked
  FROM document_files f
  JOIN document_versions v ON v.id = f.document_version_id AND v.status = 'active'
  JOIN documents d ON d.id = v.document_id AND d.status = 'active'
"""


def _baseline(f: dict) -> tuple[dict, list[str]]:
    """Со што се споредува: последната успешна проверка или поврзувањето. Враќа и состојбите од претходната."""
    # Редоследот е намерен: прво последната успешна, па последната проверка. Редовите само се додаваат, па ако
    # паралелна проверка запише ред помеѓу двете читања, второто читање го гледа и `prev` не останува празен
    # додека `last` е пополнет (порано: TypeError кога две проверки тргнуваат истовремено).
    last = db.fetch_one(
        """SELECT name, parents, md5, drive_revision_id, drive_modified_at FROM reconcile_items
            WHERE document_file_id = %s AND NOT states && ARRAY['missing', 'error']
            ORDER BY id DESC LIMIT 1""", (f["id"],))
    prev = db.fetch_one("SELECT states FROM reconcile_items WHERE document_file_id = %s ORDER BY id DESC LIMIT 1",
                        (f["id"],))
    prev_states = (prev or {}).get("states") or []
    if last:
        return last, prev_states
    parent = db.fetch_val("SELECT parent_drive_id FROM discovery_items WHERE drive_file_id = %s "
                          "ORDER BY run_id DESC LIMIT 1", (f["drive_file_id"],))
    return {"name": f["file_name"], "parents": [parent] if parent else None, "md5": f["md5"],
            "drive_revision_id": f["drive_revision_id"], "drive_modified_at": f["drive_modified_at"]}, prev_states


def check_file(f: dict, base: dict, client) -> tuple[dict[str, str], str | None, dict]:
    """Наоди {вид: објаснување}, забелешка без наод и тоа што е видено во Drive за една датотека."""
    try:
        meta = client.get_file(f["drive_file_id"])
    except GoogleApiError as exc:
        # 404 или 403 за пристап до датотеката: ја нема. Квота, исклучен API и сл. се привремени, не наод.
        gone = exc.status == 404 or (exc.status == 403 and exc.reason in _NO_ACCESS)
        return {"missing" if gone else "error": exc.human}, None, {}
    seen = {"name": meta.get("name"), "parents": meta.get("parents") or [], "md5": meta.get("md5Checksum"),
            "drive_revision_id": meta.get("headRevisionId"),
            "drive_modified_at": D._parse_time(meta.get("modifiedTime"))}
    if meta.get("trashed"):
        return {"missing": "Датотеката е во корпата на Drive."}, None, seen
    found, note = {}, None
    changed = D._changed_since_linked(base, meta)
    if changed:
        later = D._later_use({"document_id": f["document_id"], "id": f["document_version_id"]}, f["drive_file_id"])
        if later:
            note = f"Изменета за верзијата {later}, која е во подготовка."
            # Отпечатокот останува стариот: ако нацртот се откаже, промената мора да се пријави.
            seen.update({k: base[k] for k in ("md5", "drive_revision_id", "drive_modified_at")})
        else:
            found["content_changed"] = (f"Содржината во Drive е изменета (последна измена "
                                        f"{meta.get('modifiedTime') or '—'}), а во апликацијата во сила е "
                                        f"верзијата {f['version_label']}.")
    elif changed is None:
        found["unknown"] = "Drive не дава отпечаток (md5, ревизија или време) со кој може да се спореди."
    moved = []
    if base["name"] and seen["name"] != base["name"]:
        moved.append(f"Преименувана: „{base['name']}“ → „{seen['name']}“.")
    if base["parents"] is not None and set(seen["parents"]) != set(base["parents"]):
        moved.append("Преместена во друг фолдер.")
    if moved:
        found["moved"] = " ".join(moved)
    return found, note, seen


def _notify(f: dict, kind: str, detail: str, run_id: int, repeated: bool) -> bool:
    """Отвора известување или го освежува отвореното. Враќа True ако е ново."""
    if db.execute("UPDATE reconcile_notices SET last_run_id = %s, detail = %s "
                  "WHERE document_file_id = %s AND kind = %s AND status = 'open'",
                  (run_id, detail, f["id"], kind)):
        return False
    if repeated:                         # истиот наод веќе бил пријавен и затворен
        return False
    # Паралелна проверка можеби веќе го отворила истото известување.
    nid = db.fetch_val("""INSERT INTO reconcile_notices (document_file_id, kind, detail, first_run_id, last_run_id)
                          VALUES (%s, %s, %s, %s, %s)
                          ON CONFLICT (document_file_id, kind) WHERE status = 'open' DO NOTHING RETURNING id""",
                       (f["id"], kind, detail, run_id, run_id))
    if nid is None:
        return False
    audit.log("reconcile.notice_opened", entity_type="document", entity_id=f["document_id"],
              summary=f"{f['public_id']}: {KINDS[kind]}", after={"notice_id": nid, "detail": detail,
                                                                  "drive_file_id": f["drive_file_id"]})
    return True


def run(user, client, limit: int | None = BATCH, budget_s: float | None = BUDGET_S) -> dict:
    """Проверува до `limit` датотеки, најпрво најдолго непроверените. None: сите (за Cron)."""
    deadline = time.monotonic() + budget_s if budget_s else None
    run_id = db.fetch_val("INSERT INTO reconcile_runs (started_by) VALUES (%s) RETURNING id", (D._uid(user),))
    files = db.fetch_all(f"{_FILES_SQL} ORDER BY last_checked NULLS FIRST, f.id LIMIT %s", (limit,))
    counts = {"checked": 0, "unchanged": 0, "new_notices": 0, **{k: 0 for k in (*KINDS, "error")}}
    try:
        for f in files:
            if deadline and time.monotonic() > deadline:
                break
            base, prev_states = _baseline(f)
            found, note, seen = check_file(f, base, client)
            with db.tx():
                db.execute(
                    """INSERT INTO reconcile_items (run_id, document_file_id, states, detail, name, parents, md5,
                           drive_revision_id, drive_modified_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (run_id, f["id"], list(found), " ".join([*found.values(), note or ""]).strip() or None,
                     seen.get("name"), seen.get("parents"),
                     seen.get("md5"), seen.get("drive_revision_id"), seen.get("drive_modified_at")))
                for kind, detail in found.items():
                    counts[kind] += 1
                    if kind != "error":
                        # missing/unknown немаат „од кога“: исти по ред не се нов наод.
                        repeated = kind in ("missing", "unknown") and kind in prev_states
                        counts["new_notices"] += _notify(f, kind, detail, run_id, repeated)
            counts["checked"] += 1
            counts["unchanged"] += not found
    except BaseException as exc:          # и SIGTERM/KeyboardInterrupt: проверката не смее да остане „отворена“
        with db.tx():
            db.execute("UPDATE reconcile_runs SET finished_at = now(), counts = %s, error = %s WHERE id = %s",
                       (db.jsonb(counts), f"Прекинато: {exc or exc.__class__.__name__}", run_id))
            audit.log("reconcile.interrupted", entity_type="reconcile_run", entity_id=run_id,
                      summary=f"Проверката е прекината по {counts['checked']} датотеки: {exc or exc.__class__.__name__}",
                      after=counts, actor=user, actor_label=None if user else "систем")
        raise
    counts["total"] = db.fetch_val(f"SELECT count(*) FROM ({_FILES_SQL}) x") or 0
    with db.tx():
        db.execute("UPDATE reconcile_runs SET finished_at = now(), counts = %s WHERE id = %s",
                   (db.jsonb(counts), run_id))
        audit.log("reconcile.completed", entity_type="reconcile_run", entity_id=run_id,
                  summary=f"Проверени {counts['checked']} од {counts['total']} датотеки во сила; "
                          f"нови известувања: {counts['new_notices']}", after=counts,
                  actor=user, actor_label=None if user else "систем")
    return counts


def open_notices() -> list[dict]:
    return db.fetch_all(
        """SELECT n.*, f.file_name, f.web_view_link, v.document_id, v.version_label, d.public_id, d.original_code,
                  d.title
             FROM reconcile_notices n
             JOIN document_files f ON f.id = n.document_file_id
             JOIN document_versions v ON v.id = f.document_version_id
             JOIN documents d ON d.id = v.document_id
            WHERE n.status = 'open' ORDER BY n.created_at, n.id""")


def open_count() -> int:
    return db.fetch_val("SELECT count(*) FROM reconcile_notices WHERE status = 'open'") or 0


def close_notice(notice_id: int, comment: str | None, user) -> None:
    comment = (comment or "").strip()
    if not comment:
        raise D.DocError("Напишете што е направено или зошто промената е во ред.")
    with db.tx():
        n = db.fetch_one(
            """UPDATE reconcile_notices SET status = 'closed', closed_by = %s, closed_at = now(), close_comment = %s
                WHERE id = %s AND status = 'open' RETURNING document_file_id, kind, detail""",
            (D._uid(user), comment, notice_id))
        if not n:
            raise D.DocError(D.CHANGED_MEANWHILE)
        doc_id = db.fetch_val("SELECT v.document_id FROM document_files f JOIN document_versions v "
                              "ON v.id = f.document_version_id WHERE f.id = %s", (n["document_file_id"],))
        audit.log("reconcile.notice_closed", entity_type="document", entity_id=doc_id,
                  summary=f"Затворено известување: {KINDS[n['kind']]}. {comment}",
                  before={"notice_id": notice_id, "detail": n["detail"]}, after={"comment": comment})
