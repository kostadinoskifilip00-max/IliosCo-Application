"""ФАЗА 3: регистри и годишна архива (Архива Б).

Регистрите остануваат во Drive. СИНХРОНИЗАЦИЈА ги чита редовите (само читање) во
огледална табела со годишни филтри; годишното затворање ги заклучува редовите од
периодот и чува замрзната xlsx копија. Промена во Drive на ред од затворен период
не се применува, туку станува известување.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import time
from collections import Counter

import psycopg
import xlsxwriter
from openpyxl import load_workbook

from . import audit, db, pdf, settings_store, timefmt
from . import doccontrol as D
from .discovery import analysis as A
from .discovery import mapping as M
from .google import GoogleApiError

STANDARDS = {"ifs": "IFS Food v8", "globalgap": "GlobalG.A.P."}
MODES = {"external": "Надворешен", "sync": "Синхронизација", "app": "Во апликацијата"}
DATA_MODES = ("sync", "app")            # регистри со редови во базата (огледало од Drive или водени во апликацијата)
ALL_TABS = "*"
BATCH = 10
BUDGET_S = 45.0
FRESH_HOURS = 24                        # пред затворање секој извор мора да е успешно синхронизиран во овој рок
MAX_ROWS, MAX_COLS = 5000, 52
# Синхронизацијата зема заеднички, а затворањето ексклузивен клуч: не се преклопуваат.
LOCK_CLASS, LOCK_SOURCE = 7303, 7304
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
GSHEET = "application/vnd.google-apps.spreadsheet"
Err = D.DocError

_DMY = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})\b")
_YMD = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\b")


def parse_date(text: str | None) -> dt.date | None:
    """Датум како во ILIOS (дд.мм.гггг) или ISO. Сè друго: None („без датум“), без погодување."""
    t = text or ""
    m = _YMD.match(t)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = _DMY.match(t)
        if not m:
            return None
        # Претпоставка: и „/“ се чита дд/мм (македонски формат), никогаш мм/дд.
        d, mo, y = (int(x) for x in m.groups())
        if y < 100:  # две цифри: 20гг, освен ако би било повеќе од година во иднината
            y += 2000 if 2000 + y <= timefmt.today().year + 1 else 1900
    try:
        return dt.date(y, mo, d)
    except ValueError:
        return None


# ------------------------------------------------------------------ периоди
def period_bounds(standard: str, year: int) -> tuple[dt.date, dt.date, str]:
    """IFS: календарска година (по основно). GlobalG.A.P.: сезона, мора да ја постави човек."""
    key = "periods.ifs_start_month" if standard == "ifs" else "periods.gg_start_month"
    month = settings_store.get(key)
    if standard == "ifs":
        month = month or 1
    elif not month:
        raise Err("Сезоната за GlobalG.A.P. не е поставена. Внесете го првиот месец на сезоната во Поставки.")
    start = dt.date(year, int(month), 1)
    end = dt.date(year + 1, int(month), 1) - dt.timedelta(days=1)
    return start, end, str(year) if month == 1 else f"{year}/{(year + 1) % 100:02d}"


def _off_season(d: dt.date | None, standard: str) -> bool:
    if standard != "globalgap" or d is None:
        return False
    start, end = settings_store.get("periods.gg_start_month"), settings_store.get("periods.gg_season_end_month")
    if not start or not end:
        return False
    off, m = set(), end % 12 + 1
    while m != start:
        off.add(m)
        m = m % 12 + 1
    return d.month in off


# ------------------------------------------------------------------ читање од Drive
def _norm(v) -> str:
    return A.normalize_text(str(v or ""))


def _read_tabs(client, src: dict) -> tuple[list[tuple[str, list[list[str]]]], list[str]]:
    """Табовите (до MAX_ROWS × MAX_COLS) и проблемите. Преку границата не се сече тивко: се пријавува."""
    meta = client.get_file(src["drive_file_id"])
    if meta.get("trashed"):
        raise Err("Датотеката е во корпата на Drive.")
    want = src["sheet_title"].strip()

    def wanted(title):
        return want == ALL_TABS or title.strip() == want
    if meta.get("mimeType") == GSHEET:
        titles = [t["title"] for t in client.spreadsheet_tabs(src["drive_file_id"]) if wanted(t["title"])]
        grids = client.sheet_grids(src["drive_file_id"], titles, max_rows=MAX_ROWS + 1, max_col="BA") \
            if titles else {}  # BA = MAX_COLS + 1: еден ред/колона повеќе за да се открие сечењето
        tabs = [(t, [[c["v"] for c in row] for row in grids.get(t, [])]) for t in titles]
    elif meta.get("mimeType") == XLSX:
        limit = int(settings_store.get("discovery.max_excel_mb") or 15) * 1024 * 1024
        wb = load_workbook(io.BytesIO(client.download(src["drive_file_id"], max_bytes=limit)),
                           read_only=True, data_only=True)
        # Колоните A–AZ како кај Sheets: форматирани празни колони (до XFD) инаку траат минути.
        tabs = [(ws.title, [[M._cell_text(v) for v in row]
                            for row in ws.iter_rows(max_row=MAX_ROWS + 1, max_col=MAX_COLS + 1, values_only=True)])
                for ws in wb.worksheets if wanted(ws.title)]
        wb.close()
    else:
        raise Err(f"Форматот не е поддржан ({meta.get('mimeType')}). Поддржани се Google Sheet и .xlsx.")
    if want != ALL_TABS and not tabs:
        raise Err(f"Табот „{want}“ не постои во датотеката.")
    problems, out = [], []
    for title, rows in tabs:
        if len(rows) > MAX_ROWS:
            problems.append(f"Табот „{title}“ има повеќе од {MAX_ROWS} реда: прочитани се само првите {MAX_ROWS}.")
        if any(len(r) > MAX_COLS and (r[MAX_COLS] or "").strip() for r in rows):
            problems.append(f"Табот „{title}“ има податоци десно од колоната AZ ({MAX_COLS}): тие не се прочитани.")
        out.append((title, [r[:MAX_COLS] for r in rows[:MAX_ROWS]]))
    return out, problems


def _header_index(rows: list[list[str]], src: dict, reg: dict) -> int | None:
    if src["header_row"]:
        return src["header_row"] - 1 if len(rows) >= src["header_row"] else None
    want = _norm(reg["date_column"])
    for i, row in enumerate(rows[:30]):
        if want and want in (_norm(c) for c in row):
            return i
    return None


def _rows(reg: dict, src: dict, tabs) -> tuple[list[dict], int, list[str]]:
    out, sparse, problems = [], 0, []
    for title, rows in tabs:
        h = _header_index(rows, src, reg)
        if h is None:
            problems.append(f"Табот „{title}“: не е пронајдено заглавие"
                            + (f" со колоната „{reg['date_column']}“; табот е прескокнат." if reg["date_column"]
                               else "; табот е прескокнат."))
            continue
        # Уникатни имиња на колони (и за ќелиите десно од заглавието), за ниедна вредност да не се изгуби.
        headers, used = [], set()
        for i in range(max(len(r) for r in rows[h:])):
            base = ((rows[h][i] if i < len(rows[h]) else "") or "").strip() or f"Колона {i + 1}"
            name, n = base, 1
            while name in used:
                n += 1
                name = f"{base} ({n})"
            used.add(name)
            headers.append(name)
        idx = {_norm(x): i for i, x in reversed(list(enumerate(headers)))}
        missing = [c for c in (reg["date_column"], reg["status_column"], reg["responsible_column"],
                               reg["closed_column"]) if c and _norm(c) not in idx]
        if missing:
            problems.append(f"Табот „{title}“: ги нема колоните {', '.join(missing)}.")
            continue

        def col(row, name, idx=idx):
            return (row[idx[_norm(name)]] if name and idx[_norm(name)] < len(row) else "") or ""

        for n, row in enumerate(rows[h + 1:], start=h + 2):
            cells = [[headers[i], v] for i, v in enumerate(row) if i < len(headers) and (v or "").strip()]
            # shortcut: ред со една пополнета ќелија (на пр. само реден број) не е запис; се брои, не се крие тивко.
            if len(cells) < 2:
                sparse += bool(cells)
                continue
            out.append({"sheet_title": title, "row_number": n, "cells": cells,
                        "occurred_on": parse_date(col(row, reg["date_column"])) if reg["date_column"] else None,
                        "status": col(row, reg["status_column"]).strip() or None,
                        "responsible": col(row, reg["responsible_column"]).strip() or None,
                        "closed_value": col(row, reg["closed_column"]).strip() or None})
    return out, sparse, problems


def _fp(cells) -> str:
    return hashlib.sha256(json.dumps(cells, ensure_ascii=False).encode()).hexdigest()


def _is_open(reg: dict, r: dict) -> bool:
    return bool(reg["closed_column"]) and not r["closed_value"]


def label(reg: dict) -> str:
    """Назив за Audit Trail и пораки: ограничениот регистар (на пр. здравствени книшки) само со број."""
    return f"Ограничен регистар #{reg['id']}" if reg.get("restricted") and reg.get("id") else reg["name"]


def sync_source(src: dict, reg: dict, client) -> dict:
    """Ги освежува огледалните редови на еден извор. Заклучените (затворен период) не се допираат.

    Ред од затворен период што не е идентичен со заклучен ред (пренесена ставка што подоцна е
    затворена, доцна пристигнат или изменет ред) останува во огледалото, означен „надвор од архивата“,
    и влегува во известувањето: ниеден ред од Drive не исчезнува.
    """
    try:
        tabs, problems = _read_tabs(client, src)
        rows, sparse, more = _rows(reg, src, tabs)
        problems += more
    except (GoogleApiError, Err) as exc:
        msg = exc.human if isinstance(exc, GoogleApiError) else str(exc)
        # last_synced_at се поместува и при грешка, за неуспешните извори да не ги блокираат другите.
        db.execute("UPDATE register_sources SET last_synced_at = now(), last_error = %s WHERE id = %s",
                   (msg, src["id"]))
        return {"error": msg}
    periods = db.fetch_all("SELECT * FROM periods WHERE standard = %s", (reg["standard"],))
    in_period: dict[int, Counter] = {p["id"]: Counter() for p in periods}
    with db.tx():
        if not db.fetch_val("SELECT pg_try_advisory_xact_lock_shared(%s, 0)", (LOCK_CLASS,)):
            return {"error": "Годишно затворање е во тек: синхронизацијата е прескокната, обидете се повторно."}
        db.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_SOURCE, src["id"]))
        if db.fetch_val("SELECT mode FROM registers WHERE id = %s", (reg["id"],)) != "sync":
            return {"error": "Регистарот е префрлен во апликацијата: Drive повеќе не се чита."}
        locked = {p["id"]: Counter(_fp(x["cells"]) for x in db.fetch_all(
            "SELECT cells FROM register_records WHERE source_id = %s AND period_id = %s", (src["id"], p["id"])))
            for p in periods}
        spare = {k: v.copy() for k, v in locked.items()}
        db.execute("DELETE FROM register_records WHERE source_id = %s AND period_id IS NULL", (src["id"],))
        for r in rows:
            p = next((p for p in periods if r["occurred_on"] and p["start_date"] <= r["occurred_on"] <= p["end_date"]),
                     None)
            if p and not _is_open(reg, r):
                fp = _fp(r["cells"])
                in_period[p["id"]][fp] += 1
                if spare[p["id"]][fp] > 0:  # ист како заклучен ред: веќе е во архивата
                    spare[p["id"]][fp] -= 1
                    continue
            db.execute("""INSERT INTO register_records (register_id, source_id, sheet_title, row_number, cells,
                              occurred_on, status, responsible, closed_value)
                          VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                       (reg["id"], src["id"], r["sheet_title"], r["row_number"], db.jsonb(r["cells"]),
                        r["occurred_on"], r["status"], r["responsible"], r["closed_value"]))
        notices = 0
        for p in periods:
            new, gone = in_period[p["id"]] - locked[p["id"]], locked[p["id"]] - in_period[p["id"]]
            added, removed = sum(new.values()), sum(gone.values())
            if added or removed:
                state = _fp([sorted(new.items()), sorted(gone.items())])
                notices += _notice(reg, p, src, state,
                                   f"{src['file_name']}: во Drive има {added} нови или изменети и {removed} "
                                   f"отстранети или изменети редови од затворениот период {p['label']}. "
                                   "Замрзнатата копија останува важечка; новите редови се прикажани како "
                                   "„надвор од архивата“.")
        db.execute("""UPDATE register_sources SET last_synced_at = now(), last_rows = %s, last_sparse = %s,
                             last_error = %s WHERE id = %s""",
                   (len(rows), sparse, " ".join(problems) or None, src["id"]))
    return {"rows": len(rows), "sparse": sparse, "problems": problems, "notices": notices}


def _notice(reg: dict, p: dict, src: dict, state: str, detail: str) -> int:
    """Едно отворено известување по извор и период; затворено не се отвора додека разликата е иста."""
    last = db.fetch_one("""SELECT status, drive_state FROM register_notices
                            WHERE register_id = %s AND period_id = %s AND source_id = %s ORDER BY id DESC LIMIT 1""",
                        (reg["id"], p["id"], src["id"]))
    if last and last["status"] == "closed" and last["drive_state"] == state:
        return 0
    nid = db.fetch_val("""INSERT INTO register_notices (register_id, period_id, source_id, drive_state, detail)
                          VALUES (%s, %s, %s, %s, %s)
                          ON CONFLICT (register_id, period_id, source_id) WHERE status = 'open'
                          DO UPDATE SET detail = EXCLUDED.detail, drive_state = EXCLUDED.drive_state
                          RETURNING (xmax = 0)""",
                       (reg["id"], p["id"], src["id"], state, detail))
    if nid:
        audit.log("register.notice_opened", entity_type="register", entity_id=reg["id"],
                  summary=f"{label(reg)}: промена во затворен период {p['label']}",
                  after=None if reg["restricted"] else {"detail": detail})
    return int(bool(nid))


def sync(user, client, limit: int | None = BATCH, budget_s: float | None = BUDGET_S,
         register_id: int | None = None, include_restricted: bool = True) -> dict:
    """Синхронизира до `limit` извори, најпрво најдолго несинхронизираните. None: сите (за Cron)."""
    deadline = time.monotonic() + budget_s if budget_s else None
    where = """FROM register_sources s JOIN registers r ON r.id = s.register_id
                WHERE r.mode = 'sync' AND (%(reg)s::bigint IS NULL OR r.id = %(reg)s) AND (%(rx)s OR NOT r.restricted)"""
    args = {"reg": register_id, "lim": limit, "rx": include_restricted}
    total = db.fetch_val(f"SELECT count(*) {where}", args)
    sources = db.fetch_all(f"SELECT s.* {where} ORDER BY s.last_synced_at NULLS FIRST, s.id LIMIT %(lim)s", args)
    regs = {r["id"]: r for r in db.fetch_all("SELECT * FROM registers")}
    res = {"sources": 0, "rows": 0, "errors": 0, "notices": 0, "left": 0, "messages": []}
    for src in sources:
        if deadline and time.monotonic() > deadline:
            break
        r = sync_source(src, regs[src["register_id"]], client)
        res["sources"] += 1
        res["rows"] += r.get("rows", 0)
        res["errors"] += bool(r.get("error") or r.get("problems"))
        res["notices"] += r.get("notices", 0)
        res["messages"] += [r["error"]] if r.get("error") else r.get("problems", [])
    res["left"] = total - res["sources"]
    audit.log("registers.synced", entity_type="registers",
              summary=f"Синхронизирани извори: {res['sources']}, редови: {res['rows']}, со грешка: {res['errors']}",
              after={k: v for k, v in res.items() if k != "messages"}, actor=user,
              actor_label=None if user else "систем")
    return res


# ------------------------------------------------------------------ преглед и извоз
def visible_registers(can_restricted: bool) -> list[dict]:
    return db.fetch_all(
        """SELECT r.*, (SELECT count(*) FROM register_records x WHERE x.register_id = r.id) AS n_rows,
                  (SELECT count(*) FROM register_sources s WHERE s.register_id = r.id) AS n_sources,
                  (SELECT min(last_synced_at) FROM register_sources s WHERE s.register_id = r.id) AS synced_at,
                  (SELECT count(*) FROM register_notices n WHERE n.register_id = r.id AND n.status = 'open') AS n_notices
             FROM registers r WHERE %s OR NOT r.restricted ORDER BY r.standard, r.name""", (can_restricted,))


def records(reg: dict, f: dict) -> list[dict]:
    """Филтри по точка 7. Отворените ставки од претходни години остануваат видливи (точка 30.10)."""
    where, p = ["x.register_id = %(reg)s"], {"reg": reg["id"], "std": reg["standard"]}
    if f.get("nodate"):
        where.append("x.occurred_on IS NULL")
    elif f.get("year"):
        p["year"] = f["year"]
        carried = "OR (x.closed_value IS NULL AND extract(year FROM x.occurred_on) < %(year)s)" \
            if reg["closed_column"] else ""
        where.append(f"(extract(year FROM x.occurred_on) = %(year)s {carried})")
    for key, op in (("from", ">="), ("to", "<=")):
        if f.get(key):
            p[key] = f[key]
            where.append(f"x.occurred_on {op} %({key})s")
    for key in ("status", "responsible"):
        if f.get(key):
            p[key] = f[key]
            where.append(f"x.{key} = %({key})s")
    if f.get("q"):
        p["q"] = f"%{f['q']}%"
        where.append("x.cells::text ILIKE %(q)s")
    if f.get("hide_voided"):
        where.append("x.voided_at IS NULL")
    return db.fetch_all(
        f"""SELECT x.*, s.file_name, s.path, pr.label AS period_label, cu.full_name AS created_name,
                   uu.full_name AS updated_name, vu.full_name AS voided_name,
                   (x.period_id IS NULL AND EXISTS (SELECT 1 FROM periods c WHERE c.standard = %(std)s
                        AND x.occurred_on BETWEEN c.start_date AND c.end_date)) AS outside_archive
              FROM register_records x
              LEFT JOIN register_sources s ON s.id = x.source_id LEFT JOIN periods pr ON pr.id = x.period_id
              LEFT JOIN users cu ON cu.id = x.created_by LEFT JOIN users uu ON uu.id = x.updated_by
              LEFT JOIN users vu ON vu.id = x.voided_by
             WHERE {' AND '.join(where)}
             ORDER BY x.occurred_on NULLS LAST, x.entry_no NULLS LAST, s.id, x.sheet_title, x.row_number""", p)


def headers_of(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(h for r in rows for h, _v in r["cells"]))


def columns(reg: dict) -> list[dict]:
    """Колоните на регистар во апликацијата, по редоследот од Excel."""
    return db.fetch_all("SELECT * FROM register_columns WHERE register_id = %s ORDER BY position", (reg["id"],))


def column_names(reg: dict, rows: list[dict]) -> list[str]:
    """Колоните за приказ и извоз: потврдените (во апликацијата) или тие што ги има во редовите (Drive)."""
    cols = [c["name"] for c in columns(reg)] if reg.get("mode") == "app" else []
    return cols + [h for h in headers_of(rows) if h not in cols]


def ref(r: dict) -> str:
    """Каде е записот: ред во Drive (датотека / таб / ред) и/или запис во апликацијата."""
    parts = []
    if r.get("row_number") is not None:
        parts.append(" / ".join([p for p in (r.get("file_name"), r.get("sheet_title")) if p]
                                + [f"ред {r['row_number']}"]))
    if r.get("entry_no"):
        parts.append(f"запис бр. {r['entry_no']}")
    return " · ".join(parts) or "—"


def to_xlsx(reg: dict, rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    # Текстот од Drive останува текст: „=…“ не смее да стане формула во извозот ни во архивата.
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False})
    head = wb.add_format({"bold": True, "bg_color": "#E8F3E3", "border": 1, "text_wrap": True, "valign": "top"})
    ws = wb.add_worksheet("Записи")
    cols = column_names(reg, rows)
    in_app = reg.get("mode") == "app"
    fixed = (["Бр.", "Потекло", "Датум на настанување", "Затворен период", "Поништен"] if in_app
             else ["Извор", "Таб", "Ред во Drive", "Датум на настанување", "Затворен период"])
    for c, h in enumerate(fixed + cols):
        ws.write(0, c, h, head)
        ws.set_column(c, c, 18)
    for i, r in enumerate(rows, start=1):
        vals = dict(r["cells"])
        when = timefmt.fmt_date(r["occurred_on"]) if r["occurred_on"] else "без датум"
        if in_app:
            origin = f"Excel: {ref({**r, 'entry_no': None})}" if r.get("row_number") is not None else "Апликација"
            line = [r["entry_no"], origin, when, r.get("period_label") or "",
                    f"Да: {r['void_reason']}" if r.get("voided_at") else ""]
        else:
            line = [r["file_name"], r["sheet_title"], r["row_number"], when, r.get("period_label") or ""]
        for c, v in enumerate(line + [vals.get(h, "") for h in cols]):
            ws.write(i, c, v)
    ws.freeze_panes(1, 0)
    if rows:
        ws.autofilter(0, 0, len(rows), len(fixed) + len(cols) - 1)
    wb.close()
    return buf.getvalue()


def to_pdf(reg: dict, rows: list[dict], user, filters: str) -> pdf.Doc:
    """Истите редови како Excel извозот; секој запис е блок, бидејќи регистрите имаат до 52 колони."""
    d = pdf.Doc(f"Регистар: {reg['name']}", user)
    d.para(f"{label(reg)} · {filters or 'без филтри'} · записи: {len(rows)}")
    cols = column_names(reg, rows)
    for r in rows:
        vals = dict(r["cells"])
        when = timefmt.fmt_date(r["occurred_on"]) if r["occurred_on"] else "без датум"
        closed = f" · затворен период {r['period_label']}" if r.get("period_label") else ""
        void = f" · ПОНИШТЕН: {r['void_reason']}" if r.get("voided_at") else ""
        d.record(f"{when} · {ref(r)}{closed}{void}",
                 " · ".join(f"{h}: {vals[h]}" for h in cols if vals.get(h) not in (None, "")))
    return d


# ------------------------------------------------------------------ годишно затворање
def closing_report(standard: str, year: int) -> dict:
    start, end, label = period_bounds(standard, year)
    today = timefmt.today()
    overlap = db.fetch_one("SELECT label FROM periods WHERE standard = %s AND start_date <= %s AND end_date >= %s",
                           (standard, end, start))
    regs, total = [], Counter()
    for reg in db.fetch_all("SELECT * FROM registers WHERE standard = %s ORDER BY name", (standard,)):
        if reg["mode"] not in DATA_MODES:
            regs.append({"id": reg["id"], "name": reg["name"], "mode": reg["mode"], "restricted": reg["restricted"]})
            continue
        rows = db.fetch_all("SELECT occurred_on, closed_value FROM register_records WHERE register_id = %s",
                            (reg["id"],))
        in_p = [r for r in rows if r["occurred_on"] and start <= r["occurred_on"] <= end]
        srcs = db.fetch_all("SELECT last_synced_at, last_error FROM register_sources WHERE register_id = %s",
                            (reg["id"],)) if reg["mode"] == "sync" else []
        c = {"rows": len(in_p),
             "no_date": sum(r["occurred_on"] is None for r in rows),
             "future": sum(bool(r["occurred_on"] and r["occurred_on"] > today) for r in rows),
             "open": sum(_is_open(reg, r) for r in rows if r["occurred_on"] and r["occurred_on"] <= end),
             "off_season": sum(_off_season(r["occurred_on"], standard) for r in in_p),
             "stale": sum(1 for s in srcs if s["last_error"] or not s["last_synced_at"]
                          or s["last_synced_at"] < dt.datetime.now(dt.UTC) - dt.timedelta(hours=FRESH_HOURS))}
        total.update(c)
        regs.append({"id": reg["id"], "name": reg["name"], "mode": reg["mode"], "restricted": reg["restricted"], **c,
                     "no_closed_column": not reg["closed_column"]})
    return {"standard": standard, "year": year, "label": label, "start": start.isoformat(), "end": end.isoformat(),
            "ended": end < today, "already_closed": overlap["label"] if overlap else None,
            "registers": regs, "totals": dict(total)}


def redacted(report: dict) -> dict:
    """Извештај без називите на ограничените регистри (за Audit Trail и корисници без право)."""
    return {**report, "registers": [{**r, "name": label(r)} for r in report["registers"]]}


def close_period(standard: str, year: int, note: str | None, user) -> int:
    """Затворање по одобрение: замрзната xlsx копија по регистар и заклучени редови."""
    try:
        with db.tx():
            # Ексклузивно: ниедна синхронизација не ги менува редовите додека се замрзнуваат.
            db.execute("SELECT pg_advisory_xact_lock(%s, 0)", (LOCK_CLASS,))
            report = closing_report(standard, year)
            if report["already_closed"]:
                raise Err(f"Периодот се преклопува со веќе затворениот {report['already_closed']}.")
            if not report["ended"]:
                raise Err(f"Периодот {report['label']} уште не е завршен "
                          f"(до {timefmt.fmt_date(dt.date.fromisoformat(report['end']))}).")
            if report["totals"].get("stale"):
                raise Err(f"Пред затворањето секој извор мора да е успешно синхронизиран во последните {FRESH_HOURS} "
                          f"часа, без грешка: {report['totals']['stale']} извори не се. Синхронизирајте и проверете "
                          "ги грешките кај изворите.")
            start, end = dt.date.fromisoformat(report["start"]), dt.date.fromisoformat(report["end"])
            pid = db.fetch_val("""INSERT INTO periods (standard, label, start_date, end_date, report, note, closed_by)
                                  VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                               (standard, report["label"], start, end, db.jsonb(redacted(report)), note,
                                D._uid(user)))
            for reg in db.fetch_all("SELECT * FROM registers WHERE standard = %s AND mode IN ('sync', 'app')",
                                    (standard,)):
                rows = [r for r in records(reg, {"from": start, "to": end}) if not _is_open(reg, r)]
                if not rows:
                    continue
                digest = D.store_file(to_xlsx(reg, rows), XLSX, user)
                db.execute("INSERT INTO register_period_files (period_id, register_id, sha256, row_count) "
                           "VALUES (%s, %s, %s, %s)", (pid, reg["id"], digest, len(rows)))
                n = db.execute("UPDATE register_records SET period_id = %s WHERE id = ANY(%s) AND period_id IS NULL",
                               (pid, [r["id"] for r in rows]))
                if n != len(rows):
                    raise Err(f"Затворањето е прекинато: {label(reg)} се промени за време на затворањето "
                              f"({n} од {len(rows)} редови). Обидете се повторно.")
            audit.log("period.closed", entity_type="period", entity_id=pid,
                      summary=f"{STANDARDS[standard]} {report['label']}: затворен период", after=redacted(report),
                      actor=user)
    except psycopg.errors.UniqueViolation as exc:
        raise Err("Периодот е веќе затворен (го затвори друг корисник во меѓувреме).") from exc
    return pid


def close_notice(notice_id: int, comment: str | None, user) -> None:
    comment = (comment or "").strip()
    if not comment:
        raise Err("Напишете што е направено или зошто промената е во ред.")
    with db.tx():
        n = db.fetch_one("""UPDATE register_notices SET status = 'closed', closed_by = %s, closed_at = now(),
                                   close_comment = %s WHERE id = %s AND status = 'open' RETURNING register_id, detail""",
                         (D._uid(user), comment, notice_id))
        if not n:
            raise Err(D.CHANGED_MEANWHILE)
        audit.log("register.notice_closed", entity_type="register", entity_id=n["register_id"],
                  summary=f"Затворено известување: {comment}", before={"detail": n["detail"]})


# ------------------------------------------------------------------ каталог
def save_register(form, user, reg_id: int | None = None) -> int:
    name = (form.get("name") or "").strip()
    standard, mode = form.get("standard"), form.get("mode")
    if not name or standard not in STANDARDS or mode not in MODES:
        raise Err("Внесете назив, стандард и режим.")
    if reg_id:
        if db.fetch_val("SELECT mode FROM registers WHERE id = %s", (reg_id,)) == "app":
            mode = "app"                        # регистар во апликацијата не се враќа на Drive
        elif mode == "app":
            raise Err("Постоечки регистар се префрла со „Префрли во апликацијата“: последна синхронизација, "
                      "копија од Excel датотеката и потврдени колони.")
    doc_ref = (form.get("document") or "").strip()
    doc_id = None
    if doc_ref:
        doc_id = db.fetch_val("SELECT id FROM documents WHERE public_id = %s OR upper(original_code) = upper(%s)",
                              (doc_ref, doc_ref))
        if not doc_id:
            raise Err(f"Документот „{doc_ref}“ не е пронајден (внесете Document ID или код).")
    vals = {"name": name, "standard": standard, "mode": mode, "restricted": form.get("restricted") == "on",
            "document_id": doc_id, **{k: (form.get(k) or "").strip() or None for k in (
                "date_column", "status_column", "responsible_column", "closed_column", "note")}}
    try:
        with db.tx():
            if reg_id:
                before = db.fetch_one("SELECT * FROM registers WHERE id = %s", (reg_id,))
                if before["standard"] != standard and db.fetch_val(
                        "SELECT 1 FROM register_records WHERE register_id = %s AND period_id IS NOT NULL LIMIT 1",
                        (reg_id,)):
                    raise Err("Стандардот не може да се смени: регистарот има заклучени редови од затворен период.")
                db.execute(f"UPDATE registers SET {', '.join(f'{k} = %({k})s' for k in vals)} WHERE id = %(id)s",
                           {**vals, "id": reg_id})
                b, a = audit.diff({k: before[k] for k in vals}, vals)
                hide = before["restricted"] or vals["restricted"]
                audit.log("register.updated", entity_type="register", entity_id=reg_id,
                          summary=label({**vals, "id": reg_id, "restricted": hide}),
                          before={k: v for k, v in b.items() if k != "name"} if hide else b,
                          after={k: v for k, v in a.items() if k != "name"} if hide else a)
            else:
                reg_id = db.fetch_val(
                    f"INSERT INTO registers ({', '.join(vals)}, created_by) VALUES "
                    f"({', '.join(f'%({k})s' for k in vals)}, %(uid)s) RETURNING id", {**vals, "uid": D._uid(user)})
                shown = {**vals, "id": reg_id}
                audit.log("register.created", entity_type="register", entity_id=reg_id, summary=label(shown),
                          after={**vals, "name": label(shown)})
    except psycopg.errors.UniqueViolation as exc:
        raise Err(f"Регистар со називот „{name}“ веќе постои.") from exc
    return reg_id


def add_source(reg_id: int, drive_ref: str, sheet_title: str, header_row, client) -> int:
    fid = A.parse_drive_id(drive_ref)
    if not fid:
        raise Err("Внесете линк до табелата во Drive или нејзиниот ID.")
    tab = (sheet_title or "").strip() or ALL_TABS
    if header_row and not (str(header_row).isdigit() and 1 <= int(header_row) <= 100):
        raise Err("Редот со заглавија мора да е број од 1 до 100.")
    other = db.fetch_one("""SELECT r.name, r.restricted FROM register_sources s JOIN registers r ON r.id = s.register_id
                             WHERE s.drive_file_id = %s AND (s.sheet_title = %s OR %s = '*' OR s.sheet_title = '*')""",
                         (fid, tab, tab))
    if other:  # точка 30.2: еден таб е извор на само еден регистар
        raise Err(("Овој таб веќе е извор на друг регистар" if other["restricted"]
                   else f"Овој таб веќе е извор на регистарот „{other['name']}“") + ". Паралелни регистри не се дозволени.")
    try:
        meta = client.get_file(fid)
    except GoogleApiError as exc:
        raise Err(f"Датотеката не може да се отвори: {exc.human}") from exc
    reg = db.fetch_one("SELECT id, name, restricted FROM registers WHERE id = %s", (reg_id,))
    with db.tx():
        sid = db.fetch_val("""INSERT INTO register_sources (register_id, drive_file_id, file_name, sheet_title, header_row)
                              VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                           (reg_id, fid, meta.get("name") or fid, tab, int(header_row) if header_row else None))
        audit.log("register.source_added", entity_type="register", entity_id=reg_id,
                  summary=label(reg) if reg["restricted"] else f"{meta.get('name')} / {tab}",
                  after={"drive_file_id": fid, "sheet_title": tab})
    return sid


# ------------------------------------------------------------------ почетен каталог (предлог за Фаза 3)
_IFS = "IFS Food v.8/02_Имплементација/"
_REC = "IFS Food v.8/01_Основни документи/IFS_SYSTEM_NEW/"
_GG = "GLOBALG.A.P/01_ОСНОВНИ ДОКУМЕНТИ_GG/ГЛОБАЛ ГАП/"
_GGI = "GLOBALG.A.P/02_ИМПЛЕМЕНТАЦИЈА/ЕВИДЕНЦИСКИ ЛИСТИ/"
_G1 = "EL -GG-ODE-OPR-002 -ЕВИДЕНЦИЈА ЗА ЧИСТЕЊЕ И ДЕЗИНФЕКЦИЈА НА ОПРЕМА.xlsx"
# (назив, стандард, ограничен, кога датумот е нејасен: „ext“ = надворешен, „nodate“ = синхронизација без датум,
#  [(патека под коренот, табови или "*")]). Одговори на ревизорот од 01.12.2026.
SEED = [
    ("I1 Регистар за набавки", "ifs", False, "ext", [(_IFS + "01_Регистри/NAB_DOB_OSLPRO/Регистар за набавки", [
        "регистар на набавки - услуги", "Регистар на набавки - производство", "регистар на набавки - пакување"])]),
    ("I2 Регистар - записник за прием на роба", "ifs", False, "ext",
     [(_IFS + "01_Регистри/NAB_DOB_OSLPRO/Регистар - записник за прием на роба", ["прием на роба"])]),
    ("I3 Интегриран регистар на добавувачи", "ifs", False, "ext", [(
        _IFS + "01_Регистри/NAB_DOB_OSLPRO/Интегриран - електронски регистар на добавувачи",
        ["Suppliers_OCENA", "Reevaluation"])]),
    ("I4 Регистар на анализи", "ifs", False, "ext", [(_IFS + "04_2026_Analizi/Регистар на Анализи", [
        "САЛАТИ И СУРОВИНИ", "Swab_Тестови", "Вода_Бунари", "Анализи_Хлор", "Почва", "Вода_Пакување"])]),
    ("I5 Регистар на неусогласеност, жалби и отповикувања", "ifs", False, "ext", [(
        _IFS + "01_Регистри/NCR_Otpovikuvanje/РЕГИСТАР НА НЕУСОГЛАСЕНОСТ; ЖАЛБИ И ОТПОВИКУВАЊА.xlsx", ["Log"])]),
    ("I6 Одлуки за ослободување на производ", "ifs", False, "ext",
     [(_IFS + "01_Регистри/РЕГ_Oдлуки за ослободувзње на производ", ["Sheet1"])]),
    ("I29 Регистар на записи за неусогласеност, девијации, жалби и отповикување", "ifs", False, "ext", [(
        _REC + "06_NON_CONFORMITY_CAPA/04_Records/РЕГИСТАР НА ЗАПИСНИ ЗА НЕУСОГЛАСЕНОСТ; ДЕВИЈАЦИИ; ЖАЛБИ И "
        "ООТПОВИКУВАЊЕ.xlsx", ["Universal_Log"])]),
    ("I30 Регистар на записници за девијации", "ifs", False, "ext", [(
        _REC + "06_NON_CONFORMITY_CAPA/04_Records/РЕГИСТАР НА ЗАПИСНИЦИ ЗА ДЕВИЈАЦИИ.xlsx", ["Deviation Record"])]),
    # 04_Records се живи регистри (одговор на ревизорот): нејасен датум → синхронизација без датум.
    ("I10 Дневна евиденција за чистење на машини и простории", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Hygiene/"
        "04_Records/EL- HIG-PAK-003 -Дневна евиденција за чистење на машини и работни простории.xlsx", ["Sheet1"])]),
    ("I11 Одржување хигиена во заеднички простории", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Hygiene/04_Records/"
        "EL-HIG-GAR-004 -Евиденција за одржување хигиена во заеднички простории.xlsx", ["Sheet1"])]),
    ("I12 Здравствени книшки и отстранување од работа", "ifs", True, "nodate", [(_REC + "02_PRP_GMP/Hygiene/04_Records/"
        "EL-HIG-ZKN-002 - Евиденција на здравствени книшки и отстранување од работа заради здравствени причини.xlsx",
        ["Sheet1"])]),
    ("I13 Лична хигиена и заштитна опрема", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Hygiene/04_Records/"
        "EL-HIG-ZOP-001 - Евиденција за лична хигиена и користење на заштитна опрема.xlsx", ["Sheet1"])]),
    ("I14 Регистар на контрола на чистење на опрема", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/"
        "Maintenance_Calibration/05_Registers/REG-I-COP-013 -РЕГИСТАР НА КОНТРОЛА НА ЧИСТЕЊЕ НА ОПРЕМА.xlsx",
        ["Sheet1"])]),
    ("I15 Евиденција на средства за пакување", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Packaging/04_Records/"
        "ЕL-PAK-SRE-008 - виденција на средства за пакување.xlsx", ["Sheet1"])]),
    ("I16 Транспорт и дистрибуција", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Storage_Transport/04_Records/"
        "EL-CON-TRD-002-ЕЛ - ТРАНСПОРТ И ДИСТРИБУЦИЈА.xlsx", ["Sheet1"])]),
    ("I17 ККТ складирање", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Storage_Transport/04_Records/"
        "EL-PAK-CCT-004 - ЕЛ - ККТ СКЛАДИРАЊЕ.xlsx", ["Sheet1"])]),
    ("I18 Евиденциска листа за дистрибуција", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Storage_Transport/"
        "04_Records/EL-PAK-DIS-010 - Евиденциска листа за дистрибуција.xlsx", ["Sheet1"])]),
    ("I19 Складирање (температура)", "ifs", False, "nodate", [(_REC + "02_PRP_GMP/Storage_Transport/04_Records/"
        "EL-PAK-SKL-009 -ЕВИДЕНЦИСКА ЛИСТА ПРИ СКЛАДИРАЊЕ (ТЕМПЕРАТУРА).xlsx", ["Sheet1"])]),
    ("I23 Следење на залихи - салати", "ifs", False, "nodate", [(_REC + "04_PRODUCTION_CONTROL/Production_Control/"
        "04_Records/EL-I-ZAL-020 -ЕВИДЕНЦИЈА ЗА СЛЕДЕЊЕ НА ЗАЛИХИ- САЛАТИ (1).xlsx",
        ["евиденција з повлечени производ", "евиденција за следење залигхи"])]),
    ("I24 Проверка на количини", "ifs", False, "nodate", [(_REC + "04_PRODUCTION_CONTROL/Production_Control/"
        "04_Records/EL-KOL-002 - ЕВИДЕНЦИСКА ЛИСТА ЗА ПРОВЕРКА НА КОЛИЧИНИ.xlsx", ["Sheet1"])]),
    ("I25 Дневен распоред за работа", "ifs", False, "nodate", [(_REC + "04_PRODUCTION_CONTROL/Production_Control/"
        "04_Records/EL-PAK-DRR-012 - ДНЕВЕН РАСПОРЕД ЗА РАБОТА.xlsx", ["Sheet1"])]),
    ("I26 Интерна испратница за готови производи", "ifs", False, "nodate", [(_REC + "04_PRODUCTION_CONTROL/"
        "Production_Control/04_Records/EL-PAK-GOP-007 -Интерна испратница за готови производи.xlsx", ["Sheet1"])]),
    ("I27 Контролни точки PRP/OPRP", "ifs", False, "nodate", [(_REC + "04_PRODUCTION_CONTROL/Production_Control/"
        "04_Records/EL-PAK-PRP-001 -ЕВИДЕНЦИСКА ЛИСТА ЗА КОНТРОЛНИ ТОЧКИ PRPOPRP.xlsx", ["Sheet1"])]),
    ("I28 Интерна испратница на суровини", "ifs", False, "nodate", [(_REC + "04_PRODUCTION_CONTROL/"
        "Production_Control/04_Records/EL-PAK-SUR-001 -Интерна испратница на суровини - зеленчук.xlsx", ["Sheet1"])]),
    ("I31 Отстапки, девијации и корективни мерки", "ifs", False, "nodate", [(_REC + "06_NON_CONFORMITY_CAPA/"
        "04_Records/EL-PAK-DEV-006 - Евиденциска листа за отстапки, девијации и корективни мерки.xlsx", ["Sheet1"])]),
    ("I32 Регистар за состаноци", "ifs", False, "nodate", [(_REC + "08_AUDITS_MANAGEMENT/02_Internal Audit/04_Records/"
        "ФИНАЛНО - РЕГИСТАР ЗА СОСТАНОЦИ.xlsx", ["HACCP_INPUT", "IA_INPUT", "MR_INPUT"])]),
    # GlobalG.A.P.: сите три копии на G1–G4 се живи (одговор 4).
    ("G1 Чистење и дезинфекција на опрема", "globalgap", False, "ext", [
        (p + _G1, ["ЕВИДЕНЦИЈА НА ОДРЖУВАЕЕР И ДЕЗИ"]) for p in (_GG + "Евиденција/", _GG + "Регистри/", _GGI)]),
    ("G1 CAPA регистар GlobalG.A.P. (CAPA_Log)", "globalgap", False, "ext", [
        (p + _G1, ["CAPA _Log"]) for p in (_GG + "Евиденција/", _GG + "Регистри/", _GGI)]),
    ("G2 Дневна проверка на оранжерии", "globalgap", False, "ext", [
        (_GG + "Евиденција/ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx", ["Дневна проверка"]),
        (_GG + "Регистри/EL-GG-DNE-PRO -001 - ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx", ["Дневна проверка"]),
        (_GGI + "ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx", ["Дневна проверка"])]),
    ("G3 Месечно одржување на опрема", "globalgap", False, "ext", [
        (_GG + "Евиденција/МЕСЕЧНО ОДРЖУВАЊЕ НА ОПРЕМА.xlsx", ["Одржување опрема - детално"]),
        (_GG + "Регистри/ЕL - GG- ODR-OPR -MES-001 -МЕСЕЧНО ОДРЖУВАЊЕ НА ОПРЕМА И МЕХАНУЗАЦИЈА xlsx.xlsx",
         ["Одржување опрема - детално"]),
        (_GGI + "МЕСЕЧНО ОДРЖУВАЊЕ НА ОПРЕМА.xlsx", ["Одржување опрема - детално"])]),
    ("G4 Пресметки за заштита - PPP", "globalgap", False, "ext", [
        (p + "ПРЕСМЕТКИ ЗА ЗАШТИТА -PPP.xlsx", ["Набљудување", "PPP Одлука"])
        for p in (_GG + "Евиденција/", _GG + "Регистри/", _GGI)]),
    ("G5 Евиденција на временски услови", "globalgap", False, "ext",
     [(_GG + "Регистри/EL-GG-VRE-MKL-003 -ЕВИДЕНЦИЈА НА ВРЕМЕНСКИ УСЛОВИ .xlsx", ALL_TABS)]),
    ("G10 Одржување и дезинфекција на сеалки", "globalgap", False, "ext",
     [(_GG + "Регистри/Odrzuvanje_Dezinfekcija_Sealki.xlsx", ["Одржување и дезинфекција"])]),
]


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def seed(user, entries: list | None = None) -> list[dict]:
    """Го внесува почетниот каталог од предлогот (идемпотентно). Датотеките ги наоѓа во последниот
    потврден Discovery по точна патека; колоната за датум ја зема само кога е еднозначна."""
    run = db.fetch_one("SELECT id FROM discovery_runs WHERE approved_at IS NOT NULL ORDER BY id DESC LIMIT 1")
    if not run:
        raise Err("Нема потврден Discovery: прво потврдете ја интеграцијата.")
    items = {_ws(re.sub(r"^/[^/]*/", "", i["path"])).replace(" /", "/"): i for i in db.fetch_all(
        "SELECT drive_file_id, name, path, profile FROM discovery_items WHERE run_id = %s AND kind IN "
        "('gsheet', 'excel')", (run["id"],))}
    if settings_store.get("periods.gg_start_month") is None:  # одговор на ревизорот: сезона август–јуни
        settings_store.save({"periods.gg_start_month": 8, "periods.gg_season_end_month": 6}, user)
    out = []
    for name, standard, restricted, ambiguous, sources in entries or SEED:
        if db.fetch_val("SELECT 1 FROM registers WHERE name = %s", (name,)):
            out.append({"name": name, "result": "веќе постои"})
            continue
        found, notes, dates, any_dates = [], [], None, False
        for path, tabs in sources:
            item = items.get(_ws(path).replace(" /", "/"))
            if not item:
                notes.append(f"не е пронајдена: {path}")
                continue
            prof = {_ws(t.get("title")): t for t in (item["profile"] or {}).get("tabs", [])}
            for tab in ([ALL_TABS] if tabs == ALL_TABS else tabs):
                t = prof.get(_ws(tab)) if tab != ALL_TABS else None
                if tab != ALL_TABS and not t:
                    notes.append(f"табот „{tab}“ не е пронајден во {item['name']}")
                    continue
                cols = set(t.get("date_columns") or []) if t else set.intersection(
                    *[set(x.get("date_columns") or []) for x in prof.values() if x.get("date_columns")] or [set()])
                dates, any_dates = (cols if dates is None else dates & cols), any_dates or bool(cols)
                found.append((item, t["title"] if t else ALL_TABS, (t or {}).get("header_row")))
        # „ambiguous“ може да биде и име на колона: датумот е одреден однапред (на пр. Фаза 9).
        date_col = ambiguous if ambiguous not in ("ext", "nodate") else (
            next(iter(dates)) if dates and len(dates) == 1 else None)
        mode = "sync" if found and (date_col or ambiguous == "nodate") else "external"
        if found and not date_col:
            notes.append("колоната за датум не е еднозначна: изберете ја рачно" if any_dates
                         else "нема колона за датум")
        with db.tx():
            rid = db.fetch_val("""INSERT INTO registers (name, standard, mode, restricted, date_column, note, created_by)
                                  VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                               (name, standard, mode, restricted, date_col, "; ".join(notes) or None, D._uid(user)))
            for item, tab, hr in found:
                db.execute("""INSERT INTO register_sources (register_id, drive_file_id, file_name, path, sheet_title,
                                  header_row) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                           (rid, item["drive_file_id"], item["name"], item["path"], tab,
                            int(hr) if hr and tab != ALL_TABS else None))
            audit.log("register.created", entity_type="register", entity_id=rid,
                      summary=f"{label({'id': rid, 'name': name, 'restricted': restricted})} (почетен каталог)",
                      after={"mode": mode, "date_column": date_col, "sources": len(found), "notes": notes},
                      actor=user, actor_label=None if user else "систем")
        out.append({"name": name, "result": MODES[mode], "date_column": date_col, "sources": len(found),
                    "notes": notes})
    return out
