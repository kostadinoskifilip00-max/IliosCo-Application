"""ФАЗА 10: регистри во апликацијата (одлука 05.12.2026).

Податоците од Excel регистрите се префрлаат во апликацијата и работата продолжува само тука, а
документите ги генерира апликацијата. Префрлањето е по регистар и го потврдува човек: последна
синхронизација без ниту еден непрочитан ред, копија од секоја изворна датотека и потврдени колони.
Excel датотеките остануваат во Drive неменувани, како архива.

Записите не се бришат: се менуваат (пред и потоа во Audit Trail) или се поништуваат со причина.
Редовите од затворен период остануваат заклучени.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections import Counter

from . import audit, db, pdf, timefmt
from . import doccontrol as D
from . import registers as R
from .google import GoogleApiError

Err = D.DocError
KINDS = {"text": "Текст", "date": "Датум", "number": "Број", "choice": "Избор од листа"}
MAX_TEXT = 2000
MAX_CHOICES = 30
_NUM = re.compile(r"^[+-]?\d{1,15}([.,]\d{1,6})?$")


def _is_number(v: str) -> bool:
    return bool(_NUM.match(v.replace(" ", "").replace(" ", "")))


def _same(a: str | None, b: str | None) -> bool:
    return bool(a and b) and R._norm(a) == R._norm(b)


def get(reg_id: int) -> dict:
    reg = db.fetch_one("SELECT * FROM registers WHERE id = %s", (reg_id,))
    if not reg:
        raise Err("Регистарот не постои.")
    return reg


def _in_app(reg_id: int) -> dict:
    reg = get(reg_id)
    if reg["mode"] != "app":
        raise Err("Записите се внесуваат само во регистар што се води во апликацијата.")
    return reg


# ------------------------------------------------------------------ префрлање од Excel
def _ordered_rows(reg_id: int) -> list[dict]:
    return db.fetch_all("SELECT * FROM register_records WHERE register_id = %s "
                        "ORDER BY occurred_on NULLS LAST, source_id, sheet_title, row_number, id", (reg_id,))


def suggest_columns(reg: dict, rows: list[dict]) -> list[dict]:
    """Предлог за видот на секоја колона, од податоците. Човекот го потврдува или менува."""
    out = []
    for pos, name in enumerate(R.headers_of(rows), start=1):
        vals = [v.strip() for r in rows for h, v in r["cells"] if h == name and (v or "").strip()]
        seen = Counter(vals)
        is_date_col = _same(name, reg["date_column"])
        if is_date_col or (vals and sum(R.parse_date(v) is not None for v in vals) >= 0.9 * len(vals)):
            kind = "date"
        elif vals and all(_is_number(v) for v in vals):
            kind = "number"
        elif len(vals) >= 6 and 1 < len(seen) <= 10 and len(seen) * 2 <= len(vals):
            kind = "choice"
        else:
            kind = "text"
        out.append({"position": pos, "name": name, "kind": kind, "required": is_date_col, "filled": len(vals),
                    "samples": [v for v, _n in seen.most_common(3)],
                    "choices": [v for v, _n in seen.most_common(MAX_CHOICES)]})
    return out


def move_preview(reg_id: int) -> dict:
    reg = get(reg_id)
    problems, warnings = [], []
    if reg["mode"] != "sync":
        problems.append("Во апликацијата се префрла само регистар што се синхронизира од Drive.")
    sources = db.fetch_all("SELECT * FROM register_sources WHERE register_id = %s ORDER BY id", (reg_id,))
    if not sources:
        problems.append("Регистарот нема извор во Drive.")
    fresh = dt.datetime.now(dt.UTC) - dt.timedelta(hours=R.FRESH_HOURS)
    for s in sources:
        if s["last_error"]:
            problems.append(f"{s['file_name']}: {s['last_error']}")
        elif not s["last_synced_at"] or s["last_synced_at"] < fresh:
            warnings.append(f"{s['file_name']} не е синхронизиран во последните {R.FRESH_HOURS} часа. "
                            "При префрлањето се синхронизира уште еднаш.")
    rows = _ordered_rows(reg_id)
    return {"reg": reg, "sources": sources, "rows": len(rows), "problems": problems, "warnings": warnings,
            "columns": suggest_columns(reg, rows),
            "locked": sum(r["period_id"] is not None for r in rows),
            "no_date": sum(r["occurred_on"] is None for r in rows)}


def _digest(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps([[r["id"], r["cells"]] for r in rows], ensure_ascii=False,
                                     default=str).encode()).hexdigest()


def _snapshot(src: dict, client) -> tuple[bytes, str]:
    """Копија од изворната датотека во моментот на префрлањето (Google Sheet се извезува во xlsx)."""
    try:
        meta = client.get_file(src["drive_file_id"])
        if meta.get("mimeType") == R.GSHEET:
            return client.export(src["drive_file_id"], R.XLSX, D.EXPORT_LIMIT), R.XLSX
        return client.download(src["drive_file_id"], D.MAX_STORED), meta.get("mimeType") or R.XLSX
    except GoogleApiError as exc:
        raise Err(f"Копијата од „{src['file_name']}“ не може да се зачува: {D._google_message(exc)}") from exc


def move_register(reg_id: int, form, user, client) -> int:
    """Го префрла регистарот во апликацијата. Враќа колку редови се префрлени."""
    reg = get(reg_id)
    if reg["mode"] != "sync":
        raise Err("Во апликацијата се префрла само регистар што се синхронизира од Drive.")
    if form.get("confirm") != "yes":
        raise Err("Потврдете дека ги прегледавте колоните и дека Excel датотеката повеќе нема да се пополнува.")
    sources = db.fetch_all("SELECT * FROM register_sources WHERE register_id = %s ORDER BY id", (reg_id,))
    if not sources:
        raise Err("Регистарот нема извор во Drive.")
    # 1. Последна синхронизација: префрлањето се запира ако и еден ред или колона останат непрочитани.
    problems = []
    for src in sources:
        r = R.sync_source(src, reg, client)
        problems += [f"{src['file_name']}: {p}" for p in ([r["error"]] if r.get("error") else r.get("problems", []))]
    if problems:
        raise Err("Префрлањето е запрено, за да не се изгуби ниту еден ред: " + " ".join(problems))
    rows = _ordered_rows(reg_id)
    names = R.headers_of(rows)
    posted = form.getlist("col") if hasattr(form, "getlist") else list(form.get("col") or [])
    if names != posted:
        raise Err("Excel датотеката е изменета по прегледот (колоните не се исти). Отворете го прегледот повторно.")
    suggested = {c["name"]: c for c in suggest_columns(reg, rows)}
    cols = []
    for pos, name in enumerate(names, start=1):
        kind = form.get(f"kind_{pos}") if form.get(f"kind_{pos}") in KINDS else "text"
        if _same(name, reg["date_column"]):
            kind = "date"                               # колоната за датум на настанување е секогаш датум
        cols.append({"position": pos, "name": name, "kind": kind, "required": form.get(f"req_{pos}") == "on",
                     "choices": suggested[name]["choices"] if kind == "choice" else None})
    # 2. Копија од секоја изворна датотека, пред промената на режимот.
    snaps = [(src, *_snapshot(src, client)) for src in sources]
    # 3. Префрлање во една трансакција.
    with db.tx():
        db.fetch_one("SELECT id FROM registers WHERE id = %s FOR UPDATE", (reg_id,))
        for src in sources:
            db.execute("SELECT pg_advisory_xact_lock(%s, %s)", (R.LOCK_SOURCE, src["id"]))
        if db.fetch_val("SELECT mode FROM registers WHERE id = %s", (reg_id,)) != "sync":
            raise Err("Регистарот е веќе префрлен.")
        if _digest(_ordered_rows(reg_id)) != _digest(rows):
            raise Err("Регистарот се синхронизираше во меѓувреме. Обидете се повторно.")
        for c in cols:
            db.execute("INSERT INTO register_columns (register_id, position, name, kind, required, choices) "
                       "VALUES (%s, %s, %s, %s, %s, %s)",
                       (reg_id, c["position"], c["name"], c["kind"], c["required"], c["choices"]))
        db.execute("""UPDATE register_records x SET entry_no = o.n
                        FROM (SELECT id, row_number() OVER (ORDER BY occurred_on NULLS LAST, source_id, sheet_title,
                                                            row_number, id) AS n
                                FROM register_records WHERE register_id = %s) o
                       WHERE x.id = o.id""", (reg_id,))
        db.execute("INSERT INTO register_moves (register_id, rows_moved, note, moved_by) VALUES (%s, %s, %s, %s)",
                   (reg_id, len(rows), (form.get("note") or "").strip() or None, D._uid(user)))
        for src, data, mime in snaps:
            digest = D.store_file(data, mime, user)
            db.execute("INSERT INTO register_move_files (register_id, source_id, sha256, mime_type) "
                       "VALUES (%s, %s, %s, %s)", (reg_id, src["id"], digest, mime))
        db.execute("UPDATE registers SET mode = 'app' WHERE id = %s", (reg_id,))
        audit.log("register.moved", entity_type="register", entity_id=reg_id,
                  summary=f"{R.label(reg)}: префрлен во апликацијата, {len(rows)} записи",
                  after={"rows": len(rows), "columns": [f"{c['name']} ({KINDS[c['kind']]})" for c in cols]
                         if not reg["restricted"] else len(cols),
                         "sources": [s["file_name"] for s in sources] if not reg["restricted"] else len(sources)})
    return len(rows)


# ------------------------------------------------------------------ колони (за нов регистар или нова колона)
def add_column(reg_id: int, form, user) -> None:
    reg = _in_app(reg_id)
    name = (form.get("name") or "").strip()
    kind = form.get("kind") if form.get("kind") in KINDS else "text"
    if not name:
        raise Err("Внесете назив на колоната.")
    choices = None
    if kind == "choice":
        choices = list(dict.fromkeys(v.strip() for v in re.split(r"[\n;]", form.get("choices") or "") if v.strip()))
        if len(choices) < 2:
            raise Err("За избор од листа внесете барем две вредности, секоја во нов ред.")
        choices = choices[:MAX_CHOICES]
    existing = R.columns(reg)
    if any(_same(c["name"], name) for c in existing):
        raise Err(f"Колона „{name}“ веќе постои.")
    with db.tx():
        db.fetch_one("SELECT id FROM registers WHERE id = %s FOR UPDATE", (reg_id,))
        pos = (db.fetch_val("SELECT max(position) FROM register_columns WHERE register_id = %s", (reg_id,)) or 0) + 1
        db.execute("INSERT INTO register_columns (register_id, position, name, kind, required, choices) "
                   "VALUES (%s, %s, %s, %s, %s, %s)",
                   (reg_id, pos, name, kind, form.get("required") == "on", choices))
        audit.log("register.column_added", entity_type="register", entity_id=reg_id,
                  summary=f"{R.label(reg)}: нова колона „{name}“ ({KINDS[kind]})")


# ------------------------------------------------------------------ записи
def _parse(reg: dict, cols: list[dict], form) -> tuple[list[list[str]], dict]:
    cells, errors = [], []
    for c in cols:
        raw = (form.get(f"c{c['position']}") or "").strip()
        if not raw:
            if c["required"]:
                errors.append(f"„{c['name']}“ е задолжително.")
            continue
        if len(raw) > MAX_TEXT:
            errors.append(f"„{c['name']}“ е подолго од {MAX_TEXT} знаци.")
            continue
        if c["kind"] == "date":
            d = R.parse_date(raw)
            if not d:
                errors.append(f"„{c['name']}“: внесете датум.")
                continue
            raw = d.strftime("%d.%m.%Y")
        elif c["kind"] == "number" and not _is_number(raw):
            errors.append(f"„{c['name']}“: внесете број (на пр. 12 или 4,5).")
            continue
        cells.append([c["name"], raw])
    if errors:
        raise Err(" ".join(errors))
    if not cells:
        raise Err("Пополнете барем едно поле.")
    vals = dict(cells)

    def pick(col):
        return next((v for k, v in vals.items() if _same(k, col)), None) if col else None
    derived = {"occurred_on": R.parse_date(pick(reg["date_column"])) if reg["date_column"] else None,
               "status": pick(reg["status_column"]), "responsible": pick(reg["responsible_column"]),
               "closed_value": pick(reg["closed_column"])}
    return cells, derived


def _check_period(reg: dict, day: dt.date | None) -> None:
    if not day:
        return
    p = db.fetch_one("SELECT label FROM periods WHERE standard = %s AND %s BETWEEN start_date AND end_date",
                     (reg["standard"], day))
    if p:
        raise Err(f"Датумот {timefmt.fmt_date(day)} е во затворениот период {p['label']}. "
                  "Таму записите се заклучени.")


def _shown(reg: dict, cells: list[list[str]] | dict) -> dict:
    """Содржината за Audit Trail. Кај ограничен регистар (на пр. здравствени книшки) само кои колони."""
    vals = dict(cells)
    return {"колони": sorted(vals)} if reg["restricted"] else vals


def _sheet_for_new(reg_id: int) -> str | None:
    """Новиот запис го носи табот на единствениот извор (на пр. GG улогата се чита од табот)."""
    tabs = db.fetch_all("SELECT DISTINCT sheet_title FROM register_sources WHERE register_id = %s", (reg_id,))
    return tabs[0]["sheet_title"] if len(tabs) == 1 and tabs[0]["sheet_title"] != R.ALL_TABS else None


def add_record(reg_id: int, form, user) -> dict:
    reg = _in_app(reg_id)
    cols = R.columns(reg)
    if not cols:
        raise Err("Регистарот уште нема колони. Додадете ги колоните прво.")
    cells, derived = _parse(reg, cols, form)
    _check_period(reg, derived["occurred_on"])
    with db.tx():
        db.fetch_one("SELECT id FROM registers WHERE id = %s FOR UPDATE", (reg_id,))
        no = (db.fetch_val("SELECT max(entry_no) FROM register_records WHERE register_id = %s", (reg_id,)) or 0) + 1
        rid = db.fetch_val(
            """INSERT INTO register_records (register_id, sheet_title, cells, occurred_on, status, responsible,
                   closed_value, entry_no, created_by, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now()) RETURNING id""",
            (reg_id, _sheet_for_new(reg_id), db.jsonb(cells), derived["occurred_on"], derived["status"],
             derived["responsible"], derived["closed_value"], no, D._uid(user)))
        audit.log("register.record_added", entity_type="register_record", entity_id=rid,
                  summary=f"{R.label(reg)}: запис бр. {no}", after=_shown(reg, cells))
    return {"id": rid, "entry_no": no}


def get_record(reg_id: int, rec_id: int) -> dict:
    rec = db.fetch_one(
        """SELECT x.*, s.file_name, s.path, pr.label AS period_label, cu.full_name AS created_name,
                  uu.full_name AS updated_name, vu.full_name AS voided_name
             FROM register_records x LEFT JOIN register_sources s ON s.id = x.source_id
             LEFT JOIN periods pr ON pr.id = x.period_id LEFT JOIN users cu ON cu.id = x.created_by
             LEFT JOIN users uu ON uu.id = x.updated_by LEFT JOIN users vu ON vu.id = x.voided_by
            WHERE x.id = %s AND x.register_id = %s""", (rec_id, reg_id))
    if not rec:
        raise Err("Записот не постои.")
    return rec


def _editable(rec: dict) -> None:
    if rec["voided_at"]:
        raise Err("Записот е поништен и не се менува.")
    if rec["period_id"]:
        raise Err(f"Записот е од затворениот период {rec['period_label']} и е заклучен.")


def edit_record(reg_id: int, rec_id: int, form, user) -> None:
    reg = _in_app(reg_id)
    rec = get_record(reg_id, rec_id)
    _editable(rec)
    cells, derived = _parse(reg, R.columns(reg), form)
    # Вредностите во колони што ги нема во формата (на пр. дополнителни колони од Excel) остануваат.
    names = {c["name"] for c in R.columns(reg)}
    cells += [[h, v] for h, v in rec["cells"] if h not in names]
    before, after = audit.diff(dict(rec["cells"]), dict(cells))
    if not before and not after:
        raise Err("Нема промена.")
    _check_period(reg, derived["occurred_on"])
    with db.tx():
        n = db.execute(
            """UPDATE register_records SET cells = %s, occurred_on = %s, status = %s, responsible = %s,
                      closed_value = %s, updated_by = %s, updated_at = now()
                WHERE id = %s AND voided_at IS NULL AND period_id IS NULL""",
            (db.jsonb(cells), derived["occurred_on"], derived["status"], derived["responsible"],
             derived["closed_value"], D._uid(user), rec_id))
        if n != 1:
            raise Err("Записот е во меѓувреме поништен или заклучен. Освежете ја страницата.")
        audit.log("register.record_edited", entity_type="register_record", entity_id=rec_id,
                  summary=f"{R.label(reg)}: изменет запис бр. {rec['entry_no']}",
                  before=_shown(reg, before) if not reg["restricted"] else {"колони": sorted(set(before) | set(after))},
                  after=_shown(reg, after) if not reg["restricted"] else None)


def void_record(reg_id: int, rec_id: int, reason: str | None, user) -> None:
    reg = _in_app(reg_id)
    reason = (reason or "").strip()
    if not reason:
        raise Err("Наведете причина за поништување.")
    rec = get_record(reg_id, rec_id)
    _editable(rec)
    with db.tx():
        n = db.execute("""UPDATE register_records SET voided_by = %s, voided_at = now(), void_reason = %s
                           WHERE id = %s AND voided_at IS NULL AND period_id IS NULL""",
                       (D._uid(user), reason, rec_id))
        if n != 1:
            raise Err("Записот е во меѓувреме поништен или заклучен. Освежете ја страницата.")
        audit.log("register.record_voided", entity_type="register_record", entity_id=rec_id,
                  summary=f"{R.label(reg)}: поништен запис бр. {rec['entry_no']}: {reason}")


def history(rec_id: int) -> list[dict]:
    return db.fetch_all("""SELECT a.*, u.full_name FROM audit_log a LEFT JOIN users u ON u.id = a.actor_user_id
                            WHERE a.entity_type = 'register_record' AND a.entity_id = %s ORDER BY a.id""",
                        (str(rec_id),))


# ------------------------------------------------------------------ документ за еден запис
def record_pdf(reg: dict, rec: dict, user) -> pdf.Doc:
    cols = R.column_names(reg, [rec])
    vals = dict(rec["cells"])
    d = pdf.Doc(f"{reg['name']}: запис бр. {rec['entry_no']}", user)
    d.para(f"{R.STANDARDS[reg['standard']]} · {R.ref(rec)}"
           + (f" · датум на настанување {timefmt.fmt_date(rec['occurred_on'])}" if rec["occurred_on"] else ""))
    if rec["voided_at"]:
        d.heading(f"ПОНИШТЕН ЗАПИС: {rec['void_reason']}")
    d.table(["Поле", "Вредност"], [[c, vals.get(c, "")] for c in cols], widths=(60, 120))
    meta = []
    if rec["created_at"]:
        meta.append(f"Внесено: {rec['created_name'] or '—'}, {timefmt.fmt_datetime(rec['created_at'])}")
    elif rec["row_number"] is not None:
        meta.append(f"Префрлено од Excel: {R.ref({**rec, 'entry_no': None})}")
    if rec["updated_at"]:
        meta.append(f"Последна измена: {rec['updated_name'] or '—'}, {timefmt.fmt_datetime(rec['updated_at'])}")
    if rec["voided_at"]:
        meta.append(f"Поништено: {rec['voided_name'] or '—'}, {timefmt.fmt_datetime(rec['voided_at'])}")
    if rec["period_label"]:
        meta.append(f"Заклучено во затворениот период {rec['period_label']}")
    for line in meta:
        d.para(line, size=8)
    d.para("Изготвил: ______________________        Одобрил: ______________________", size=9)
    return d


# ------------------------------------------------------------------ за задачите (ФАЗА 10, „+ Задача“)
def ensure_columns(reg_id: int, specs: list[tuple[str, str, list[str] | None]], user) -> list[str]:
    """Ги додава колоните што ги нема (на пр. „Број“, „Итност“, „Статус“ за регистарот на налозите)."""
    reg = _in_app(reg_id)
    have = {R._norm(c["name"]) for c in R.columns(reg)}
    added = []
    for name, kind, choices in specs:
        if R._norm(name) not in have:
            add_column(reg_id, {"name": name, "kind": kind, "choices": "\n".join(choices or [])}, user)
            added.append(name)
    return added


def set_values(reg_id: int, rec_id: int, values: dict[str, str], user) -> bool:
    """Ги менува само дадените колони, преку истата проверка и Audit Trail како рачната измена.
    Враќа False ако записот е поништен или заклучен (затворен период): тогаш останува каков што е."""
    reg = _in_app(reg_id)
    rec = get_record(reg_id, rec_id)
    if rec["voided_at"] or rec["period_id"]:
        return False
    cells = dict(rec["cells"])
    wanted = {R._norm(k): v for k, v in values.items()}
    form = {f"c{c['position']}": wanted.get(R._norm(c["name"]), cells.get(c["name"], "")) for c in R.columns(reg)}
    try:
        edit_record(reg_id, rec_id, form, user)
    except Err as exc:
        if str(exc) != "Нема промена.":
            raise
    return True
