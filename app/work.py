"""ФАЗА 10: „+ Задача“ (функционална спецификација од 05.12.2026, точки 2–5).

Видови: налог за набавки, обука и интерна ревизија (секој запишува ред во својот регистар во
апликацијата, со број, итност и статус) и задача од мастер-планот (активност). Секоја задача има
итност („За веднаш“ или „Редовно“), рок, одговорен, статус (Отворена, Во тек, Одложена, Затворена,
Откажана), повеќе прикачени датотеки и документ (PDF) што го генерира апликацијата.
Ништо не се брише; затворената задача не се менува; секоја промена е во Audit Trail.
"""
from __future__ import annotations

import datetime as dt
import mimetypes

from . import audit, db, pdf, settings_store, timefmt
from . import doccontrol as D
from . import register_app as RA
from . import registers as R

Err = D.DocError
KINDS = {
    "purchase_order": {"label": "Налог за набавки", "prefix": "НН", "doc": "Налог за набавка"},
    "training": {"label": "Обука", "prefix": "ОБ", "doc": "Запис за обука"},
    "internal_audit": {"label": "Интерна ревизија", "prefix": "ИР", "doc": "Интерна ревизија"},
    "task": {"label": "Задача од мастер-планот", "prefix": "ЗД", "doc": "Задача"},
}
REGISTER_KINDS = ("purchase_order", "training", "internal_audit")
NEEDS_FILES = ("training", "internal_audit")      # без доказ (извештај, листа на присутни) не се затвора
URGENCY = {"urgent": "За веднаш", "regular": "Редовно"}
STATUS = {"open": ("Отворена", "plain"), "in_progress": ("Во тек", "run"), "postponed": ("Одложена", "warn"),
          "closed": ("Затворена", "ok"), "cancelled": ("Откажана", "plain")}
OPEN = ("open", "in_progress", "postponed")
SYSTEM_COLUMNS = [("Број", "text", None), ("Итност", "choice", list(URGENCY.values())),
                  ("Статус", "choice", [v[0] for v in STATUS.values()])]
SYSTEM_NAMES = {R._norm(n) for n, _k, _c in SYSTEM_COLUMNS}
MAX_FILES = 20
MAX_FOLLOWUPS = 5
NOTIFY_DAYS = 7


def _key(kind: str) -> str:
    return f"work.register.{kind}"


def register_for(kind: str) -> dict | None:
    rid = settings_store.get(_key(kind))
    if not rid:
        return None
    reg = db.fetch_one("SELECT * FROM registers WHERE id = %s AND mode = 'app'", (int(rid),))
    return reg


def form_columns(reg: dict | None) -> list[dict]:
    """Полињата во формата: колоните на регистарот без системските (број, итност, статус)."""
    return [c for c in R.columns(reg) if R._norm(c["name"]) not in SYSTEM_NAMES] if reg else []


def set_register(kind: str, reg_id: int | None, user) -> list[str]:
    """Го поврзува видот со регистар во апликацијата и ги додава колоните „Број“, „Итност“, „Статус“."""
    if kind not in REGISTER_KINDS:
        raise Err("Непознат вид задача.")
    added = []
    if reg_id:
        reg = db.fetch_one("SELECT * FROM registers WHERE id = %s", (reg_id,))
        if not reg or reg["mode"] != "app":
            raise Err("Изберете регистар што се води во апликацијата.")
        with db.tx():
            added = RA.ensure_columns(reg_id, SYSTEM_COLUMNS, user)
            if not reg["status_column"]:
                db.execute("UPDATE registers SET status_column = 'Статус' WHERE id = %s", (reg_id,))
            settings_store.save({_key(kind): reg_id}, user)
    else:
        settings_store.save({_key(kind): None}, user)
    return added


def _users() -> dict[int, dict]:
    return {u["id"]: u for u in db.fetch_all("SELECT id, full_name, email FROM users WHERE is_active")}


def _date(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _next_no(kind: str, today: dt.date) -> str:
    n = db.fetch_val("""INSERT INTO work_seq (kind, year, last) VALUES (%s, %s, 1)
                        ON CONFLICT (kind, year) DO UPDATE SET last = work_seq.last + 1 RETURNING last""",
                     (kind, today.year))
    return f"{KINDS[kind]['prefix']}-{today.year}-{n:04d}"


def _store_files(item_id: int, files: list, user) -> int:
    n = 0
    for f in files:
        name = (getattr(f, "filename", "") or "").strip().replace("/", "-")[:200]
        if not name:
            continue
        data = f.read()
        if not data:
            raise Err(f"Датотеката „{name}“ е празна.")
        mime = getattr(f, "mimetype", None) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        digest = D.store_file(data, mime, user)
        db.execute("INSERT INTO work_item_files (work_item_id, sha256, file_name, mime_type, uploaded_by) "
                   "VALUES (%s, %s, %s, %s, %s)", (item_id, digest, name, mime, D._uid(user)))
        n += 1
    return n


def _register_form(reg: dict, form, no: str, urgency: str) -> dict:
    system = {"број": no, "итност": URGENCY[urgency], "статус": STATUS["open"][0]}
    out = {}
    for c in R.columns(reg):
        key = R._norm(c["name"])
        out[f"c{c['position']}"] = system[key] if key in system else (form.get(f"c{c['position']}") or "")
    return out


def _insert(kind: str, no: str, title: str, urgency: str, due: dt.date, assignee: int | None, user, **extra) -> int:
    cols = {"public_no": no, "kind": kind, "urgency": urgency, "title": title, "due_on": due,
            "assignee_id": assignee, "created_by": D._uid(user), **extra}
    return db.fetch_val(f"INSERT INTO work_items ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                        "RETURNING id", tuple(cols.values()))


def create(kind: str, form, files: list, user) -> dict:
    if kind not in KINDS:
        raise Err("Непознат вид задача.")
    today = timefmt.today()
    urgency = form.get("urgency") if form.get("urgency") in URGENCY else "regular"
    due = _date(form.get("due_on")) or (today if urgency == "urgent" else None)
    if not due:
        raise Err("Внесете рок.")
    if due < today:
        raise Err("Рокот не може да е во минатото.")
    users = _users()
    raw = (form.get("assignee") or "").strip()
    assignee = int(raw) if raw.isdigit() and int(raw) in users else None
    files = [f for f in files if getattr(f, "filename", "")]
    if len(files) > MAX_FILES:
        raise Err(f"Најмногу {MAX_FILES} датотеки одеднаш.")
    title = (form.get("title") or "").strip()
    definition = None
    if kind == "task":
        raw_def = (form.get("definition") or "").strip()
        if raw_def.isdigit():
            definition = db.fetch_one("SELECT * FROM activity_definitions WHERE id = %s AND is_active",
                                      (int(raw_def),))
            if not definition:
                raise Err("Активноста не постои или не е потврдена.")
            title = title or " ".join(x for x in (definition["code"], definition["title"]) if x)
            assignee = assignee or definition["responsible_user_id"]
        if not title:
            raise Err("Изберете активност од мастер-планот или внесете назив на задачата.")
    reg = register_for(kind) if kind in REGISTER_KINDS else None
    if kind in REGISTER_KINDS and not reg:
        raise Err(f"Регистарот за „{KINDS[kind]['label']}“ не е поставен. Го избира администраторот во "
                  "„Налози и задачи → Поставки“.")
    if not title and reg:
        # Без внесен назив: првите две текстуални полиња (на пр. добавувач и производ, тема и категорија).
        parts = [(form.get(f"c{c['position']}") or "").strip() for c in form_columns(reg)
                 if c["kind"] in ("text", "choice")]
        title = " · ".join([x for x in parts if x][:2])[:160]
    followups = _followups(form, users, today) if kind == "internal_audit" else []
    assignee = assignee or D._uid(user)
    with db.tx():
        no = _next_no(kind, today)
        extra = {"note": (form.get("note") or "").strip() or None}
        if definition:
            extra["definition_id"] = definition["id"]
        if reg:
            rec = RA.add_record(reg["id"], _register_form(reg, form, no, urgency), user)
            extra.update(register_id=reg["id"], record_id=rec["id"])
        title = title or KINDS[kind]["doc"]
        wid = _insert(kind, no, title, urgency, due, assignee, user, **extra)
        n_files = _store_files(wid, files, user)
        for f in followups:
            cno = _next_no("task", today)
            _insert("task", cno, f["title"], "regular", f["due"], f["assignee"], user, parent_id=wid,
                    note=f"Следен чекор од {no}")
        audit.log("work.created", entity_type="work_item", entity_id=wid,
                  summary=f"{no} {KINDS[kind]['label']}: {title}" + (" (За веднаш)" if urgency == "urgent" else ""),
                  after={"рок": due.isoformat(), "одговорен": users.get(assignee, {}).get("full_name"),
                         "датотеки": n_files, "следни чекори": len(followups)})
    return {"id": wid, "public_no": no}


def _followups(form, users: dict, today: dt.date) -> list[dict]:
    out = []
    for i in range(1, MAX_FOLLOWUPS + 1):
        what = (form.get(f"next_title_{i}") or "").strip()
        if not what:
            continue
        who, due = (form.get(f"next_user_{i}") or "").strip(), _date(form.get(f"next_due_{i}"))
        if not who.isdigit() or int(who) not in users:
            raise Err(f"Следен чекор „{what}“: изберете одговорен.")
        if not due or due < today:
            raise Err(f"Следен чекор „{what}“: внесете рок (денес или подоцна).")
        out.append({"title": what, "assignee": int(who), "due": due})
    return out


# ------------------------------------------------------------------ читање
_ITEM_SQL = """
SELECT w.*, a.full_name AS assignee_name, c.full_name AS created_name, u.full_name AS updated_name,
       cl.full_name AS closed_name, r.name AS register_name, x.entry_no, p.public_no AS parent_no,
       (SELECT count(*) FROM work_item_files f WHERE f.work_item_id = w.id) AS n_files
  FROM work_items w
  LEFT JOIN users a ON a.id = w.assignee_id LEFT JOIN users c ON c.id = w.created_by
  LEFT JOIN users u ON u.id = w.updated_by LEFT JOIN users cl ON cl.id = w.closed_by
  LEFT JOIN registers r ON r.id = w.register_id LEFT JOIN register_records x ON x.id = w.record_id
  LEFT JOIN work_items p ON p.id = w.parent_id
"""


def get(item_id: int) -> dict:
    item = db.fetch_one(f"{_ITEM_SQL} WHERE w.id = %s", (item_id,))
    if not item:
        raise Err("Задачата не постои.")
    return item


def files(item_id: int) -> list[dict]:
    return db.fetch_all("""SELECT f.*, u.full_name FROM work_item_files f JOIN users u ON u.id = f.uploaded_by
                            WHERE f.work_item_id = %s ORDER BY f.id""", (item_id,))


def children(item_id: int) -> list[dict]:
    return db.fetch_all(f"{_ITEM_SQL} WHERE w.parent_id = %s ORDER BY w.id", (item_id,))


TABS = {"mine": "Мои", "urgent": "За веднаш", "overdue": "Задоцнети", "open": "Сите отворени",
        "missing": "Без документ", "done": "Затворени и откажани"}


def _tab_where(tab: str) -> str:
    return {
        "mine": "w.status IN ('open', 'in_progress', 'postponed') AND w.assignee_id = %(me)s",
        "urgent": "w.status IN ('open', 'in_progress', 'postponed') AND w.urgency = 'urgent'",
        "overdue": "w.status IN ('open', 'in_progress', 'postponed') AND w.due_on < %(today)s",
        "open": "w.status IN ('open', 'in_progress', 'postponed')",
        "missing": "w.status <> 'cancelled' AND w.kind IN ('training', 'internal_audit') "
                   "AND NOT EXISTS (SELECT 1 FROM work_item_files f WHERE f.work_item_id = w.id)",
        "done": "w.status IN ('closed', 'cancelled')",
    }[tab]


def list_items(tab: str, me: int, kind: str = "", q: str = "") -> tuple[list[dict], dict[str, int]]:
    tab = tab if tab in TABS else "mine"
    p = {"me": me, "today": timefmt.today(), "kind": kind, "q": f"%{q.strip()}%"}
    counts = {t: db.fetch_val(f"SELECT count(*) FROM work_items w WHERE {_tab_where(t)}", p) or 0 for t in TABS}
    extra = (" AND w.kind = %(kind)s" if kind in KINDS else "") + \
        (" AND (w.public_no ILIKE %(q)s OR w.title ILIKE %(q)s)" if q.strip() else "")
    rows = db.fetch_all(f"{_ITEM_SQL} WHERE {_tab_where(tab)}{extra} "
                        "ORDER BY (w.urgency = 'urgent' AND w.status IN ('open', 'in_progress')) DESC, "
                        "w.due_on, w.id LIMIT 300", p)
    return rows, counts


def summary(user_id: int | None = None) -> dict:
    """За контролната табла: итни, задоцнети, во тек, без документ."""
    p = {"today": timefmt.today(), "me": user_id}
    mine = " AND w.assignee_id = %(me)s" if user_id else ""
    out = db.fetch_one(f"""SELECT
        count(*) FILTER (WHERE w.status IN ('open', 'in_progress') AND w.urgency = 'urgent') AS urgent,
        count(*) FILTER (WHERE w.status IN ('open', 'in_progress', 'postponed') AND w.due_on < %(today)s) AS overdue,
        count(*) FILTER (WHERE w.status = 'in_progress') AS in_progress,
        count(*) FILTER (WHERE w.status <> 'cancelled' AND w.kind IN ('training', 'internal_audit')
                           AND NOT EXISTS (SELECT 1 FROM work_item_files f WHERE f.work_item_id = w.id)) AS missing
        FROM work_items w WHERE true{mine}""", p)
    out["top"] = db.fetch_all(
        f"""{_ITEM_SQL} WHERE w.status IN ('open', 'in_progress', 'postponed')
                 AND (w.urgency = 'urgent' OR w.due_on < %(today)s){mine}
            ORDER BY (w.urgency = 'urgent') DESC, w.due_on, w.id LIMIT 8""", p)
    return out


def digest_rows(user_id: int, today: dt.date) -> list[dict]:
    """За дневниот преглед по е-пошта: отворени со рок за 7 дена или итни."""
    return db.fetch_all("""SELECT due_on, title, public_no AS code, urgency FROM work_items
                            WHERE assignee_id = %s AND status IN ('open', 'in_progress', 'postponed')
                              AND (due_on <= %s OR urgency = 'urgent') ORDER BY due_on, id""",
                        (user_id, today + dt.timedelta(days=NOTIFY_DAYS)))


# ------------------------------------------------------------------ промени
def set_status(item_id: int, status: str, form, user) -> None:
    item = get(item_id)
    if item["status"] in ("closed", "cancelled"):
        raise Err("Задачата е затворена или откажана и не се менува.")
    if status not in STATUS or status == item["status"]:
        raise Err("Изберете нов статус.")
    note = (form.get("note") or "").strip() or None
    due = item["due_on"]
    if status in ("postponed", "cancelled") and not note:
        raise Err("Наведете причина.")
    if status == "postponed":
        due = _date(form.get("due_on"))
        if not due or due < timefmt.today():
            raise Err("Внесете нов рок (денес или подоцна).")
    if status == "closed" and item["kind"] in NEEDS_FILES and not item["n_files"]:
        raise Err("Прикачете барем еден документ (извештај, листа на присутни, сертификат) пред затворање.")
    closing = status in ("closed", "cancelled")
    with db.tx():
        n = db.execute(
            """UPDATE work_items SET status = %s, status_note = COALESCE(%s, status_note), due_on = %s,
                      updated_by = %s, updated_at = now(), closed_by = %s, closed_at = CASE WHEN %s THEN now() END
                WHERE id = %s AND status = %s""",
            (status, note, due, D._uid(user), D._uid(user) if closing else None, closing, item_id, item["status"]))
        if n != 1:
            raise Err("Задачата е во меѓувреме сменета. Освежете ја страницата.")
        if item["record_id"]:
            RA.set_values(item["register_id"], item["record_id"], {"Статус": STATUS[status][0]}, user)
        audit.log("work.status", entity_type="work_item", entity_id=item_id,
                  summary=f"{item['public_no']}: {STATUS[item['status']][0]} → {STATUS[status][0]}"
                          + (f": {note}" if note else ""),
                  before={"статус": STATUS[item["status"]][0], "рок": item["due_on"].isoformat()},
                  after={"статус": STATUS[status][0], "рок": due.isoformat()})


def add_files(item_id: int, files: list, user) -> int:
    item = get(item_id)
    if item["status"] == "cancelled":
        raise Err("Задачата е откажана.")
    files = [f for f in files if getattr(f, "filename", "")]
    if not files:
        raise Err("Изберете датотека.")
    if len(files) > MAX_FILES:
        raise Err(f"Најмногу {MAX_FILES} датотеки одеднаш.")
    with db.tx():
        n = _store_files(item_id, files, user)
        audit.log("work.files_added", entity_type="work_item", entity_id=item_id,
                  summary=f"{item['public_no']}: прикачени {n} датотеки",
                  after={"датотеки": [f.filename for f in files]})
    return n


def get_file(item_id: int, file_id: int) -> dict | None:
    return db.fetch_one("""SELECT f.*, s.content FROM work_item_files f JOIN stored_files s ON s.sha256 = f.sha256
                            WHERE f.id = %s AND f.work_item_id = %s""", (file_id, item_id))


# ------------------------------------------------------------------ документ
def item_pdf(item: dict, user) -> pdf.Doc:
    k = KINDS[item["kind"]]
    d = pdf.Doc(f"{k['doc']} бр. {item['public_no']}", user)
    d.para(f"{item['title']} · {URGENCY[item['urgency']]} · статус: {STATUS[item['status']][0]}")
    rows = [["Рок", timefmt.fmt_date(item["due_on"])], ["Одговорен", item["assignee_name"] or "—"],
            ["Отворил", f"{item['created_name']}, {timefmt.fmt_datetime(item['created_at'])}"]]
    if item["parent_no"]:
        rows.append(["Следен чекор од", item["parent_no"]])
    if item["note"]:
        rows.append(["Белешка", item["note"]])
    if item["status_note"]:
        rows.append(["Причина / белешка за статусот", item["status_note"]])
    if item["closed_at"]:
        rows.append([STATUS[item["status"]][0], f"{item['closed_name']}, {timefmt.fmt_datetime(item['closed_at'])}"])
    d.table(["Поле", "Вредност"], rows, widths=(60, 120))
    if item["record_id"]:
        rec = RA.get_record(item["register_id"], item["record_id"])
        vals = dict(rec["cells"])
        d.heading(f"{item['register_name']}, запис бр. {rec['entry_no']}")
        d.table(["Колона", "Вредност"], [[c, vals.get(c, "")] for c in R.column_names(
            {"id": item["register_id"], "mode": "app"}, [rec])], widths=(60, 120))
    fs = files(item["id"])
    if fs:
        d.heading("Прикачени документи")
        d.table(["Датотека", "Прикачил"], [[f["file_name"], f"{f['full_name']}, {timefmt.fmt_datetime(f['uploaded_at'])}"]
                                           for f in fs], widths=(110, 70))
    kids = children(item["id"])
    if kids:
        d.heading("Следни чекори")
        d.table(["Број", "Што", "Одговорен", "Рок", "Статус"],
                [[c["public_no"], c["title"], c["assignee_name"] or "—", timefmt.fmt_date(c["due_on"]),
                  STATUS[c["status"]][0]] for c in kids], widths=(28, 72, 36, 22, 22))
    d.para("Изготвил: ______________________        Одобрил: ______________________", size=9)
    return d
