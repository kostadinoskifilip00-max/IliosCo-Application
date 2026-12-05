"""ФАЗА 7: интерни проверки — годишен план, чек-листа, наоди (точка 20).

Неусогласеностите и CAPA остануваат во постојните Excel регистри (одговор 1в на ревизорот);
апликацијата ги прикажува (синхронизираните регистри од Фаза 3) и за секој наод бара број на
неусогласеноста во регистарот. Чек-листите се само од документите на ILIOS: GG/GRASP од табот
P&Cs на нивната xlsx, IFS внесена еднаш од EL-I-IPR-001 и одобрена. Ништо не се измислува.
"""
from __future__ import annotations

import datetime as dt
import html
import io
import re

from openpyxl import load_workbook

from . import audit, db
from . import doccontrol as D
from .discovery import analysis as A
from .doccontrol import DocError as Err
from .doccontrol import _uid
from .google import GoogleApiError

KINDS = {"internal_audit": "Интерна проверка", "recall_test": "Тест за отповикување"}
RESULTS = {"C": "Усогласено", "NC": "Неусогласено", "NA": "Не е применливо"}
CLASSES = {"minor": "Minor", "major": "Major", "critical": "Critical"}  # една скала за сите (одговор 3)
STATUSES = {"planned": "Планирана", "in_progress": "Во тек", "completed": "Завршена"}
MAX_XLSX = 15 * 1024 * 1024


def safe_name(name: str | None) -> str:
    """Име на прикачена датотека без контролни знаци и патеки (заглавјето Content-Disposition)."""
    return re.sub(r'[\x00-\x1f\x7f/\\"]', "", name or "").strip() or "dokument"


def _clean(v) -> str:
    return "" if v is None else str(v).strip()


# ------------------------------------------------------------------ чек-листи
def parse_pcs(data: bytes, sheet_title: str | None = None) -> tuple[str, list[dict]]:
    """Табот P&Cs од официјалната GG/GRASP xlsx → прашања. Колоните се по наслов „PIGUID“ и
    „NA Exempt“ (по него: оддел, принцип, критериум, ниво — насловите се на различни јазици)."""
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:  # openpyxl фрла различни грешки за датотека што не е xlsx
        raise Err(f"Датотеката не е xlsx работна книга што може да се отвори ({exc.__class__.__name__}). "
                  "Изберете ја официјалната xlsx чек-листа.") from exc
    want = html.unescape(sheet_title or "P&Cs").strip().lower()
    ws = next((w for w in wb.worksheets if html.unescape(w.title).strip().lower() == want), None)
    if ws is None:
        raise Err(f"Табот „{sheet_title or 'P&Cs'}“ го нема. Табови: {', '.join(w.title for w in wb.worksheets)}.")
    head = [_clean(c.value) for c in next(ws.iter_rows(max_row=1), ())]
    if "PIGUID" not in head or "NA Exempt" not in head:
        raise Err("Табот нема колони „PIGUID“ и „NA Exempt“: не е во форматот на официјалната чек-листа.")
    pi, base = head.index("PIGUID"), head.index("NA Exempt") + 1
    items, section = [], None
    for n, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        row = list(row) + [None] * (base + 4 - len(row))
        code, req, crit, level = (_clean(v) for v in row[base:base + 4])
        if not _clean(row[pi]):
            if code and code != "-":
                section = code
            continue
        bad = [v for v in (code, req, crit, level) if v.startswith("#") and v.rstrip("!?").upper() in
               ("#REF", "#N/A", "#VALUE", "#NAME", "#DIV/0", "#NULL", "#NUM")]
        items.append({"section": section, "code": code, "requirement": req or "(празно прашање во табелата)",
                      "criteria": crit, "level": level, "source_row": n,
                      "problem": f"Грешка во ќелија: {', '.join(bad)}" if bad else
                      (None if req else "Празно прашање во табелата")})
    if not items:
        raise Err("Во табот нема прашања (редови со PIGUID).")
    return ws.title, items


def parse_manual(text: str) -> list[dict]:
    """IFS: прашањата од EL-I-IPR-001, по едно во ред; „## оддел“ почнува нов оддел."""
    items, section = [], None
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("##"):
            section = line.lstrip("#").strip() or None
        elif line:
            items.append({"section": section, "code": None, "requirement": line, "criteria": None, "level": None,
                          "source_row": None, "problem": None})
    if not items:
        raise Err("Внесете ги прашањата од документот, по едно во ред.")
    return items


def create_checklist(form, user, client) -> int:
    name, standard, source = (form.get(k, "").strip() for k in ("name", "standard", "source"))
    if not name or standard not in ("ifs", "globalgap") or source not in ("xlsx", "manual"):
        raise Err("Внесете назив, стандард и извор на чек-листата.")
    fid = A.parse_drive_id(form.get("drive") or "")
    if not fid:
        raise Err("Внесете линк до оригиналот во Drive (xlsx чек-листа или документот EL-I-IPR-001).")
    try:
        meta = client.get_file(fid)
        sheet, items = parse_pcs(client.download(fid, MAX_XLSX), form.get("sheet_title")) if source == "xlsx" \
            else (None, parse_manual(form.get("items")))
    except GoogleApiError as exc:
        raise Err(f"Датотеката не може да се прочита: {exc.human}") from exc
    with db.tx():
        cid = db.fetch_val("""INSERT INTO audit_checklists (name, standard, source, drive_file_id, file_name, sheet_title,
                                  created_by) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                           (name, standard, source, fid, meta.get("name") or fid, sheet, _uid(user)))
        for i, it in enumerate(items, start=1):
            db.execute("""INSERT INTO audit_checklist_items (checklist_id, seq, section, code, requirement, criteria, level,
                              source_row, problem) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                       (cid, i, it["section"], it["code"], it["requirement"], it["criteria"], it["level"],
                        it["source_row"], it["problem"]))
        audit.log("audit.checklist_created", entity_type="audit_checklist", entity_id=cid,
                  summary=f"{name}: {len(items)} прашања од „{meta.get('name')}“",
                  after={"problems": sum(1 for it in items if it["problem"])})
    return cid


def approve_checklist(cid: int, user) -> None:
    with db.tx():
        n = db.execute("UPDATE audit_checklists SET status = 'approved', approved_by = %s, approved_at = now() "
                       "WHERE id = %s AND status = 'draft'", (_uid(user), cid))
        if not n:
            raise Err("Чек-листата е веќе одобрена или не постои.")
        audit.log("audit.checklist_approved", entity_type="audit_checklist", entity_id=cid, summary="Одобрена чек-листа")


# ------------------------------------------------------------------ план и изведување
def _conflict(auditor_id: int, area: str) -> str | None:
    """Одговор 5: предупреди (не забранувај) кога ревизорот е одговорен за областа."""
    r = db.fetch_one(
        """SELECT area FROM responsibilities WHERE user_id = %s AND (valid_to IS NULL OR valid_to >= current_date)
             AND (lower(btrim(area)) LIKE '%%' || lower(btrim(%s)) || '%%'
                  OR lower(btrim(%s)) LIKE '%%' || lower(btrim(area)) || '%%') LIMIT 1""", (auditor_id, area, area))
    return f"Ревизорот е одговорен за областа „{r['area']}“: проверката не е независна." if r else None


def plan(form, user) -> tuple[int, str | None]:
    f = {k: (form.get(k) or "").strip() for k in ("year", "month", "kind", "standard", "area", "auditor", "checklist")}
    if not (f["year"].isdigit() and 2000 <= int(f["year"]) <= 2100 and f["month"].isdigit() and 1 <= int(f["month"]) <= 12):
        raise Err("Внесете година и месец (1–12).")
    if f["kind"] not in KINDS or f["standard"] not in ("ifs", "globalgap") or not f["area"] or not f["auditor"].isdigit():
        raise Err("Внесете вид, стандард, област и ревизор.")
    if not db.fetch_val("SELECT 1 FROM users WHERE id = %s AND is_active", (int(f["auditor"]),)):
        raise Err("Ревизорот не е активен корисник.")
    cl = int(f["checklist"]) if f["checklist"].isdigit() else None
    c = db.fetch_one("SELECT status, standard FROM audit_checklists WHERE id = %s", (cl,)) if cl else None
    if cl and (not c or c["status"] != "approved"):
        raise Err("Може да се избере само одобрена чек-листа.")
    if c and c["standard"] != f["standard"]:
        raise Err("Чек-листата е за друг стандард од проверката.")
    if f["kind"] == "internal_audit" and not cl:
        raise Err("Интерната проверка бара одобрена чек-листа.")
    warn = _conflict(int(f["auditor"]), f["area"])
    with db.tx():
        aid = db.fetch_val("""INSERT INTO audits (year, planned_month, kind, standard, area, auditor_id, checklist_id,
                                  independence_warning, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                           (int(f["year"]), int(f["month"]), f["kind"], f["standard"], f["area"], int(f["auditor"]), cl,
                            warn, _uid(user)))
        audit.log("audit.planned", entity_type="audit", entity_id=aid,
                  summary=f"{KINDS[f['kind']]} {f['year']}-{int(f['month']):02d}: {f['area']}" + (f" ({warn})" if warn else ""),
                  after={k: f[k] for k in ("year", "month", "kind", "standard", "area", "auditor", "checklist")})
    return aid, warn


def get(aid: int) -> dict | None:
    return db.fetch_one("""SELECT a.*, u.full_name AS auditor_name, c.name AS checklist_name
                             FROM audits a JOIN users u ON u.id = a.auditor_id
                             LEFT JOIN audit_checklists c ON c.id = a.checklist_id WHERE a.id = %s""", (aid,))


def items_with_answers(a: dict) -> list[dict]:
    if not a["checklist_id"]:
        return []
    return db.fetch_all("""SELECT i.*, x.result, x.note, x.evidence, f.public_id AS finding
                             FROM audit_checklist_items i
                             LEFT JOIN audit_answers x ON x.item_id = i.id AND x.audit_id = %s
                             LEFT JOIN audit_findings f ON f.item_id = i.id AND f.audit_id = %s
                            WHERE i.checklist_id = %s ORDER BY i.seq""", (a["id"], a["id"], a["checklist_id"]))


def findings(aid: int | None = None, open_only: bool = False) -> list[dict]:
    where = ["true"]
    if aid:
        where.append("f.audit_id = %(aid)s")
    if open_only:
        where.append("f.status = 'open'")
    return db.fetch_all(f"""SELECT f.*, a.area, a.standard, i.code AS item_code
                              FROM audit_findings f JOIN audits a ON a.id = f.audit_id
                              LEFT JOIN audit_checklist_items i ON i.id = f.item_id
                             WHERE {' AND '.join(where)} ORDER BY f.id""", {"aid": aid})


def _add_finding(a: dict, item_id, description: str, classification: str, user, responsible=None, due=None) -> str:
    if classification not in CLASSES:
        raise Err("Неусогласеноста бара класификација (Minor / Major / Critical).")
    if not (description or "").strip():
        raise Err("Наодот бара опис.")
    prefix = "RT" if a["kind"] == "recall_test" else "IA"
    n = db.fetch_val("SELECT count(*) FROM audit_findings WHERE audit_id = %s", (a["id"],)) + 1
    pid = f"{prefix}-{a['year']}-{a['id']:03d}-{n:02d}"
    db.execute("""INSERT INTO audit_findings (public_id, audit_id, item_id, description, classification, responsible,
                      due_date, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
               (pid, a["id"], item_id, description.strip(), classification, responsible, due, _uid(user)))
    audit.log("audit.finding_opened", entity_type="audit_finding", entity_id=pid,
              summary=f"{pid} ({CLASSES[classification]}): {description.strip()[:200]}")
    return pid


def _open(aid: int) -> dict:
    a = get(aid)
    if not a:
        raise Err("Проверката не постои.")
    if a["status"] == "completed":
        raise Err("Проверката е завршена и не се менува.")
    return a


def save_answers(aid: int, form, user) -> int:
    """Одговори по прашања. „Неусогласено“ секогаш отвора наод (одговор 2а)."""
    a = _open(aid)
    changed = 0
    with db.tx():
        for it in items_with_answers(a):
            res = form.get(f"r{it['id']}") or ""
            note, ev = (form.get(f"n{it['id']}") or "").strip(), (form.get(f"e{it['id']}") or "").strip()
            if res not in RESULTS or (res, note, ev) == (it["result"], it["note"] or "", it["evidence"] or ""):
                continue
            if res != "NC" and it["finding"]:
                raise Err(f"Прашањето {it['code'] or it['seq']} веќе има наод {it['finding']}: одговорот останува „неусогласено“.")
            if res == "NC" and not it["finding"]:
                _add_finding(a, it["id"], note or it["requirement"], form.get(f"c{it['id']}") or "", user)
            db.execute("""INSERT INTO audit_answers (audit_id, item_id, result, note, evidence, answered_by)
                          VALUES (%s, %s, %s, %s, %s, %s)
                          ON CONFLICT (audit_id, item_id) DO UPDATE SET result = EXCLUDED.result, note = EXCLUDED.note,
                             evidence = EXCLUDED.evidence, answered_by = EXCLUDED.answered_by, answered_at = now()""",
                       (aid, it["id"], res, note or None, ev or None, _uid(user)))
            changed += 1
        if changed and a["status"] == "planned":
            db.execute("UPDATE audits SET status = 'in_progress' WHERE id = %s", (aid,))
        if changed:
            audit.log("audit.answers_saved", entity_type="audit", entity_id=aid, summary=f"Зачувани {changed} одговори")
    return changed


def _due(value: str | None) -> dt.date | None:
    v = (value or "").strip()
    if not v:
        return None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(v, fmt).date()
        except ValueError:
            pass
    raise Err(f"Неважечки рок „{v}“. Внесете датум како 31.12.2026.")


def add_finding(aid: int, form, user) -> str:
    a = _open(aid)
    due = _due(form.get("due_date"))
    desc = (form.get("description") or "").strip()
    with db.tx():
        dup = db.fetch_val("""SELECT public_id FROM audit_findings WHERE audit_id = %s AND item_id IS NULL
                               AND lower(btrim(description)) = lower(%s)""", (aid, desc))
        if dup:     # двоен клик или повторно праќање на формата
            raise Err(f"Ист наод веќе постои: {dup}.")
        if a["status"] == "planned":
            db.execute("UPDATE audits SET status = 'in_progress' WHERE id = %s", (aid,))
        return _add_finding(a, None, desc, form.get("classification") or "", user,
                            (form.get("responsible") or "").strip() or None, due)


def complete(aid: int, summary: str | None, user) -> None:
    a = _open(aid)
    if not (summary or "").strip():
        raise Err("Внесете заклучок од проверката.")
    missing = sum(1 for it in items_with_answers(a) if not it["result"])
    if missing:
        raise Err(f"Неодговорени прашања: {missing}. Секое прашање мора да има одговор.")
    with db.tx():
        db.execute("""UPDATE audits SET status = 'completed', summary = %s, completed_by = %s, completed_at = now()
                       WHERE id = %s AND status <> 'completed'""", (summary.strip(), _uid(user), aid))
        audit.log("audit.completed", entity_type="audit", entity_id=aid, summary=f"Завршена: {a['area']}")


def update_finding(fid: int, form, user) -> None:
    due = _due(form.get("due_date"))
    vals = {k: (form.get(k) or "").strip() or None for k in ("responsible", "evidence", "nc_ref")}
    with db.tx():
        before = db.fetch_one("SELECT responsible, due_date, evidence, nc_ref FROM audit_findings WHERE id = %s AND "
                              "status = 'open' AND close_submitted_at IS NULL FOR UPDATE", (fid,))
        if not before:
            raise Err("Наодот е затворен, е поднесен за затворање (чека раководството) или не постои.")
        db.execute("UPDATE audit_findings SET responsible = %s, due_date = %s, evidence = %s, nc_ref = %s WHERE id = %s",
                   (vals["responsible"], due, vals["evidence"], vals["nc_ref"], fid))
        b, a = audit.diff({k: str(v or "") for k, v in before.items()},
                          {**{k: v or "" for k, v in vals.items()}, "due_date": str(due or "")})
        audit.log("audit.finding_updated", entity_type="audit_finding", entity_id=fid, before=b, after=a)


def submit_closure(fid: int, form, upload, user) -> None:
    """Чекор 1 (Quality Manager): финален документ, потпишан според обрасците, бр. во регистарот и проверка на
    ефективност. Наодот останува отворен додека раководството не го одобри (ревизорот, Ф7, 02.12.2026)."""
    comment = (form.get("comment") or "").strip()
    if not comment:
        raise Err("Опишете ја проверката на ефективност.")
    url = (form.get("document_url") or "").strip() or None
    data = upload.read() if upload else b""
    if url and not url.startswith("https://"):
        raise Err("Линкот до финалниот документ мора да почнува со https:// (на пр. до датотеката во Drive).")
    if not url and not data:
        raise Err("Прикачете го финалниот потпишан документ или внесете линк до него.")
    with db.tx():
        f = db.fetch_one("SELECT public_id, nc_ref, close_submitted_at FROM audit_findings WHERE id = %s "
                         "AND status = 'open' FOR UPDATE", (fid,))
        if not f:
            raise Err("Наодот е затворен или не постои.")
        if f["close_submitted_at"]:
            raise Err("Затворањето е веќе поднесено и чека одобрување од раководството.")
        if not f["nc_ref"]:
            raise Err("Внесете го бројот на неусогласеноста/CAPA од Excel регистарот пред затворање.")
        sha = D.store_file(data, upload.mimetype or "application/octet-stream", user) if data else None
        name = safe_name(upload.filename)[:200] if data else None
        db.execute("""UPDATE audit_findings SET close_comment = %s, close_document_sha256 = %s, close_document_url = %s,
                          close_document_name = %s, close_submitted_by = %s, close_submitted_at = now() WHERE id = %s""",
                   (comment, sha, url, name, _uid(user), fid))
        audit.log("audit.finding_close_submitted", entity_type="audit_finding", entity_id=f["public_id"],
                  summary=f"{f['public_id']}: поднесено затворање со финален документ",
                  after={"sha256": sha, "url": url, "name": name, "comment": comment[:500]})


def decide_closure(fid: int, approve: bool, note: str | None, user) -> None:
    """Чекор 2 (раководство): одобрува (наодот се затвора, повеќе не се менува) или враќа со причина."""
    note = (note or "").strip()
    if not approve and not note:
        raise Err("Наведете зошто затворањето се враќа.")
    with db.tx():
        f = db.fetch_one("SELECT public_id, close_submitted_at, close_submitted_by FROM audit_findings WHERE id = %s "
                         "AND status = 'open' FOR UPDATE", (fid,))
        if not f or not f["close_submitted_at"]:
            raise Err("Нема поднесено затворање за одобрување.")
        if approve:
            if f["close_submitted_by"] == _uid(user):
                raise Err("Затворањето го одобрува друго лице, не тоа што го поднело.")
            db.execute("UPDATE audit_findings SET status = 'closed', closed_by = %s, closed_at = now() WHERE id = %s",
                       (_uid(user), fid))
            audit.log("audit.finding_closed", entity_type="audit_finding", entity_id=f["public_id"],
                      summary=f"{f['public_id']} затворен: одобрено од раководството" + (f". {note[:200]}" if note else ""))
        else:
            db.execute("""UPDATE audit_findings SET close_submitted_by = NULL, close_submitted_at = NULL,
                              close_document_sha256 = NULL, close_document_url = NULL, close_document_name = NULL
                           WHERE id = %s""", (fid,))
            audit.log("audit.finding_close_returned", entity_type="audit_finding", entity_id=f["public_id"],
                      summary=f"{f['public_id']}: затворањето е вратено. {note[:300]}")


# ------------------------------------------------------------------ преглед на неусогласености и CAPA
def capa_registers(can_restricted: bool) -> list[dict]:
    return db.fetch_all("""SELECT r.*, (SELECT count(*) FROM register_records x WHERE x.register_id = r.id
                                            AND x.voided_at IS NULL) AS n_rows,
                                  (SELECT count(*) FROM register_records x WHERE x.register_id = r.id
                                     AND x.voided_at IS NULL
                                     AND r.closed_column IS NOT NULL AND x.closed_value IS NULL) AS n_open
                             FROM registers r WHERE r.capa_view AND (%s OR NOT r.restricted)
                            ORDER BY r.standard, r.name""", (can_restricted,))


def open_rows(reg_ids: list[int], limit: int = 300) -> list[dict]:
    return db.fetch_all("""SELECT x.*, r.name AS register_name, s.file_name FROM register_records x
                             JOIN registers r ON r.id = x.register_id LEFT JOIN register_sources s ON s.id = x.source_id
                            WHERE x.register_id = ANY(%s) AND r.closed_column IS NOT NULL AND x.closed_value IS NULL
                              AND x.voided_at IS NULL
                            ORDER BY x.occurred_on NULLS LAST, r.name, x.entry_no, x.row_number LIMIT %s""",
                        (reg_ids, limit))


def set_capa_view(ids: list[int], user, can_restricted: bool) -> None:
    with db.tx():
        before = [r["id"] for r in db.fetch_all("SELECT id FROM registers WHERE capa_view ORDER BY id")]
        db.execute("UPDATE registers SET capa_view = (id = ANY(%s)) WHERE %s OR NOT restricted", (ids, can_restricted))
        after = [r["id"] for r in db.fetch_all("SELECT id FROM registers WHERE capa_view ORDER BY id")]
        if before != after:
            audit.log("audit.capa_registers_changed", entity_type="register", summary="Регистри во прегледот на CAPA",
                      before={"ids": before}, after={"ids": after})

