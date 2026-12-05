"""ФАЗА 4: календар на активности, центар за задачи и известувања (точки 10, 14, 15, 24).

Дефинициите се предлози од Master Mapping (табовите со периодичност се главни, одлука на Боби);
активни се дури по потврда. Задачата се затвора само со доказ и потоа не се менува.
Известувањата во апликацијата се пресметуваат од задачите (нема посебна табела за нив).
"""
from __future__ import annotations

import calendar
import datetime as dt
import logging
import re
import threading

from flask import current_app

from . import audit, db, settings_store, timefmt
from . import doccontrol as D
from . import registers as R
from .discovery import analysis as A

Err = D.DocError
log = logging.getLogger(__name__)
STANDARDS = R.STANDARDS
PERIODICITY = {
    "daily": "дневно (пон–саб)", "weekly": "неделно", "twice_monthly": "двапати месечно",
    "monthly": "месечно", "quarterly": "квартално", "yearly": "годишно", "event": "на настан",
}
LEVELS = {"fill": "пополнува", "control": "контролира", "verify": "верификува", "review": "преглед на документ"}
NOTIFY_DAYS = 7          # известување 7 дена пред рокот (Боби, прашање 8)
REVIEW_SOON_DAYS = 30
EVENT_TABS = ("по потреба", "при промена на систем")
PERIODIC_TABS = {"дневно": "daily", "неделно": "weekly", "месечно": "monthly", "квартално": "quarterly",
                 "годишно": "yearly"}
SCHEDULE_TAB = "распоред на обврски"
_MONTHS = ("јануари", "февруари", "март", "април", "мај", "јуни", "јули", "август", "септември", "октомври",
           "ноември", "декември")


# Редоследот е важен (подолгите први); None = непрецизна периодичност, ја одредува човек.
_FREQ = (("2хмесечно", "twice_monthly"), ("2xмесечно", "twice_monthly"), ("двапатимесечно", "twice_monthly"),
         ("тримесечно", "quarterly"), ("шестмесечно", None), ("полумесечно", None), ("полугодишно", None),
         ("двонеделно", None), ("квартално", "quarterly"), ("годишно", "yearly"), ("потреба", "event"),
         ("дневно", "daily"), ("неделно", "weekly"), ("месечно", "monthly"))


def _freqs(text: str | None, extra: tuple = ()) -> list[str] | None:
    t = re.sub(r"\s+", "", A.normalize_text(text))
    found = []
    for key, val in _FREQ + extra:
        if key in t:
            if val is None:
                return None
            found.append(val)
            t = t.replace(key, "")
    return list(dict.fromkeys(found))


def parse_periodicities(text: str | None) -> list[str]:
    """Како parse_periodicity; текст со „дневно“ и „неделно“ дава посебна активност за секоја точно препознаена
    периодичност (ревизорот, Ф4, 02.12.2026), на пр. „дневно/ при косење, неделно на трактори, месечно…“.
    Непрецизна периодичност (двонеделно, полугодишно…) не се погодува: празно, човек одлучува."""
    one = parse_periodicity(text)
    if one:
        return [one]
    found = _freqs(text)
    # Само комбинацијата со „дневно“ и „неделно“ (одговор на ревизорот); другите комбинации ги одредува човек.
    return found if found and {"daily", "weekly"} <= set(found) else []


def parse_periodicity(text: str | None) -> str | None:
    """Една периодичност од текст во табела; повеќе или непозната: None (човек одлучува)."""
    found = _freqs(text, (("при", "event"),))
    return found[0] if found and len(found) == 1 else None


REVIEW_YEAR_DEFAULT = 2026   # месец без година = 2026; потоа годишно (ревизорот, Ф4, 02.12.2026)


def parse_month_year(text: str | None, default_year: int | None = None) -> dt.date | None:
    """„април 2027“ → 30.04.2027 (крај на месецот). Без година: default_year, или None."""
    t = A.normalize_text(text)
    m = re.search(r"(\d{4})", t)
    month = next((i + 1 for i, name in enumerate(_MONTHS) if name in t), None)
    if not month or not (m or default_year):
        return None
    y = int(m.group(1)) if m else default_year
    return dt.date(y, month, calendar.monthrange(y, month)[1])


def _clamp(y: int, m: int, d: int) -> dt.date:
    return dt.date(y, m, min(d, calendar.monthrange(y, m)[1]))


def _add_months(d: dt.date, n: int, day: int) -> dt.date:
    m = d.month - 1 + n
    return _clamp(d.year + m // 12, m % 12 + 1, day)


def occurrences(periodicity: str, anchor: dt.date, start: dt.date, end: dt.date) -> list[dt.date]:
    """Роковите меѓу start и end (вклучително), според периодичноста, почнувајќи од anchor."""
    out: list[dt.date] = []
    if periodicity == "event" or end < start:
        return out
    if periodicity == "daily":                      # пон–саб (Боби, прашање 5)
        d = max(anchor, start)
        while d <= end:
            if d.weekday() < 6:
                out.append(d)
            d += dt.timedelta(days=1)
        return out
    if periodicity == "weekly":
        d = anchor
        while d <= end:
            if d >= start:
                out.append(d)
            d += dt.timedelta(days=7)
        return out
    if periodicity == "twice_monthly":              # двапати месечно (Боби, прашање 4): ден a и a+15
        a = anchor.day if anchor.day <= 15 else anchor.day - 15
        n = 0
        while True:
            first = _add_months(anchor.replace(day=1), n, a)
            if first > end:
                return out
            for d in (first, _clamp(first.year, first.month, a + 15)):
                if anchor <= d and start <= d <= end:
                    out.append(d)
            n += 1
    step = {"monthly": 1, "quarterly": 3, "yearly": 12}[periodicity]
    n = 0
    while True:
        d = _add_months(anchor, n * step, anchor.day)
        if d > end:
            return out
        if d >= start:
            out.append(d)
        n += 1


def current_period_end(standard: str, today: dt.date) -> dt.date:
    if standard == "ifs":
        return dt.date(today.year, 12, 31)
    start_month = int(settings_store.get("periods.gg_start_month") or 0)
    if not start_month:
        raise Err("Сезоната за GlobalG.A.P. не е поставена (Поставки), па GG задачите не може да се планираат.")
    year = today.year if today.month >= start_month else today.year - 1
    return R.period_bounds("globalgap", year)[1]


# ------------------------------------------------------------------ предлози
def _cell(row: list[dict], i: int | None) -> str:
    return (row[i]["v"] if i is not None and i < len(row) else "") or ""


def _link(row: list[dict], i: int | None) -> str | None:
    if i is None or i >= len(row):
        return None
    return next(iter(row[i].get("links") or []), None)


def _col(header: list[str], *keys: str) -> int | None:
    return next((i for i, h in enumerate(header) for k in keys if k in h), None)


def _insert(d: dict, docs: dict) -> bool:
    d["code_norm"] = A.translit_code(d.get("code")) or None
    d["document_id"] = docs.get(d["code_norm"])
    return bool(db.fetch_val(
        """INSERT INTO activity_definitions (standard, source, source_ref, code, code_norm, title, level, periodicity,
               periodicity_text, responsible_text, control_text, evidence_text, drive_url, document_id, anchor_date)
           VALUES (%(standard)s, %(source)s, %(source_ref)s, %(code)s, %(code_norm)s, %(title)s, %(level)s,
                   %(periodicity)s, %(periodicity_text)s, %(responsible_text)s, %(control_text)s, %(evidence_text)s,
                   %(drive_url)s, %(document_id)s, %(anchor_date)s)
           ON CONFLICT DO NOTHING RETURNING id""",
        {"control_text": None, "evidence_text": None, "drive_url": None, "anchor_date": None,
         "responsible_text": None, "periodicity_text": None, **d}))


def propose(user, client) -> dict:
    """Предлози од MM-IFS (табови + распоред на обврски), MM-GG и рокови за преглед. Само читање од Drive.
    shortcut: постоечки предлог не се ажурира ако табелата се смени; доволно до прва измена на табелите."""
    approved = db.fetch_one("SELECT id FROM discovery_runs WHERE approved_at IS NOT NULL ORDER BY id DESC LIMIT 1")
    if not approved:
        raise Err("Нема потврден интеграциски извештај (Discovery). Предлозите се прават од потврдената Master Mapping.")
    mm_ifs = (settings_store.get("drive.master_mapping_file_id") or "").strip()
    if not mm_ifs:
        raise Err("Master Mapping за IFS не е избрана во Поставки.")
    docs = {A.translit_code(r["original_code"]): r["id"] for r in db.fetch_all(
        "SELECT id, original_code FROM documents WHERE status = 'active' AND original_code IS NOT NULL")}
    res = {"created": 0, "seen": 0, "unparsed": [], "no_year": 0}

    def add(d):
        res["seen"] += 1
        res["created"] += _insert(d, docs)

    titles = [t["title"] for t in client.spreadsheet_tabs(mm_ifs)]
    wanted = {t: t.strip().lower() for t in titles}
    wanted = {t: k for t, k in wanted.items() if k in PERIODIC_TABS or k in EVENT_TABS or k == SCHEDULE_TAB}
    grids = client.sheet_grids(mm_ifs, list(wanted)) if wanted else {}
    tab_codes = set()
    with db.tx():
        for title, key in wanted.items():
            if key == SCHEDULE_TAB:
                continue
            rows = grids.get(title) or []
            hdr_i = next((i for i, r in enumerate(rows[:10]) if A.normalize_text(_cell(r, 0)) == "id"), None)
            if hdr_i is None:
                res["unparsed"].append(f"{title.strip()}: нема ред со заглавие „ID“")
                continue
            h = [A.normalize_text(c["v"]) for c in rows[hdr_i]]
            i_name, i_link = _col(h, "назив"), _col(h, "линк")
            i_resp = _col(h, "реал", "подготв", "одговорни лица")
            i_resp = i_resp if i_resp is not None else _col(h, "одговор")
            i_ctrl = _col(h, "контрол")
            for n, r in enumerate(rows[hdr_i + 1:], start=hdr_i + 2):
                code, name = _cell(r, 0).strip(), _cell(r, i_name).strip()
                if not code or not name:
                    continue
                tab_codes.add(A.translit_code(code))
                add({"standard": "ifs", "source": "tab", "source_ref": f"{title.strip()}#{n}", "code": code,
                     "title": name, "level": "fill", "periodicity": PERIODIC_TABS.get(key, "event"),
                     "periodicity_text": title.strip(), "responsible_text": _cell(r, i_resp).strip() or None,
                     "control_text": _cell(r, i_ctrl).strip() or None, "drive_url": _link(r, i_link)})
        # „распоред на обврски“: само записите што ги нема во табовите (табовите се главни, прашање 2).
        for title, key in wanted.items():
            if key != SCHEDULE_TAB:
                continue
            rows = grids.get(title) or []
            hdr_i = next((i for i, r in enumerate(rows[:15])
                          if any(A.normalize_text(c["v"]).startswith("шифра") for c in r)), None)
            if hdr_i is None:
                res["unparsed"].append(f"{title.strip()}: нема ред со заглавие „Шифра“")
                continue
            c0 = next(i for i, c in enumerate(rows[hdr_i]) if A.normalize_text(c["v"]).startswith("шифра"))
            for n, r in enumerate(rows[hdr_i + 1:], start=hdr_i + 2):
                code, name = _cell(r, c0).strip(), _cell(r, c0 + 1).strip()
                # Табот има повеќе делови, секој со свое заглавие „Шифра…“: тоа не е запис.
                if not code or not name or A.normalize_text(code).startswith("шифра") \
                        or A.translit_code(code) in tab_codes:
                    continue
                for level, who, when in (("fill", 3, 4), ("control", 5, 6), ("verify", 7, 8)):
                    text = _cell(r, c0 + when).strip()
                    if not text and not _cell(r, c0 + who).strip():
                        continue
                    pers = parse_periodicities(text)
                    if not pers:
                        res["unparsed"].append(f"{title.strip()} ред {n} ({code}, {LEVELS[level]}): „{text}“")
                    for per in pers:
                        add({"standard": "ifs", "source": "raspored", "source_ref": f"{title.strip()}#{n}",
                             "code": code, "title": name, "level": level, "periodicity": per, "periodicity_text": text,
                             "responsible_text": _cell(r, c0 + who).strip() or None,
                             "evidence_text": _cell(r, c0 + 9).strip() or None})
        # MM-GG (колона ФРЕКВЕНЦИЈА) и роковите за преглед од двете листи — од потврдениот Discovery.
        rows = db.fetch_all(
            """SELECT r.*, i.web_view_link FROM discovery_mapping_rows r
                 LEFT JOIN discovery_items i ON i.run_id = r.run_id AND i.drive_file_id = r.matched_drive_file_id
                WHERE r.run_id = %s ORDER BY r.source, r.row_number""", (approved["id"],))
        for r in rows:
            cells = {A.normalize_text(k): (v or "") for k, v in (r["cells"] or {}).items()}
            code, name = (r["code"] or "").strip(), (r["title"] or "").strip()
            if not name:
                continue
            ref = f"{r['sheet_title'].strip()}#{r['row_number']}"
            if r["source"] == "globalgap" and cells.get("фреквенција", "").strip():
                text = cells["фреквенција"].strip()
                pers = parse_periodicities(text)
                if not pers:
                    res["unparsed"].append(f"MM-GG ред {r['row_number']} ({code or name}): „{text}“")
                for per in pers:
                    add({"standard": "globalgap", "source": "gg_list", "source_ref": ref, "code": code or None,
                         "title": name, "level": "fill", "periodicity": per, "periodicity_text": text,
                         "responsible_text": (cells.get("одговрност за следење") or cells.get("одговорен") or "").strip()
                         or None, "drive_url": r["web_view_link"]})
            nxt = cells.get("следна верификација") if r["source"] == "ifs" else cells.get("следна евалуација")
            freq = cells.get("фреквенција за верификација") if r["source"] == "ifs" else cells.get("период на евалуација")
            if not (nxt or "").strip() or ("12" not in (freq or "") and "13" not in (freq or "")):
                continue
            due = parse_month_year(nxt)
            if due is None:
                due = parse_month_year(nxt, REVIEW_YEAR_DEFAULT)
                if due is None:
                    res["unparsed"].append(f"Преглед {code or name}: „{nxt.strip()}“ (нема месец)")
                    continue
                res["no_year"] += 1           # месец без година: 2026, потоа годишно

            # „13 месеци“ е печатна грешка за 12 (Боби, прашање 11): прегледот е годишен.
            add({"standard": r["source"], "source": "review", "source_ref": ref, "code": code or None, "title": name,
                 "level": "review", "periodicity": "yearly", "periodicity_text": (freq or "").strip(),
                 "anchor_date": due, "drive_url": r["web_view_link"]})
        audit.log("activity.proposed", entity_type="activity_definitions",
                  summary=f"Предлози за активности: нови {res['created']}, вкупно видени {res['seen']}, "
                          f"непрепознаени {len(res['unparsed'])}, без година (земена {REVIEW_YEAR_DEFAULT}) {res['no_year']}",
                  after={k: v for k, v in res.items() if k != "unparsed"}, actor=user)
    return res


# ------------------------------------------------------------------ потврда и планирање
def get_definition(def_id: int) -> dict:
    d = db.fetch_one("SELECT * FROM activity_definitions WHERE id = %s", (def_id,))
    if not d:
        raise Err("Дефиницијата не постои.")
    return d


def confirm(def_id: int, form, user) -> int:
    d = get_definition(def_id)
    if d["is_active"]:
        raise Err("Дефиницијата е веќе потврдена.")
    uid = form.get("responsible_user_id") or ""
    if not uid.isdigit() or not db.fetch_val("SELECT 1 FROM users WHERE id = %s AND is_active", (int(uid),)):
        raise Err("Изберете одговорен корисник.")
    anchor = None
    if d["periodicity"] != "event":
        try:
            anchor = dt.date.fromisoformat(form.get("anchor_date") or "")
        except ValueError:
            raise Err("Внесете го првиот рок (датум).") from None
    reg = form.get("register_id") or ""
    reg_id = int(reg) if reg.isdigit() else None
    if reg_id and not db.fetch_val("SELECT 1 FROM registers WHERE id = %s", (reg_id,)):
        raise Err("Регистарот не постои.")
    evidence = (form.get("evidence_text") or "").strip() or d["evidence_text"]
    with db.tx():
        db.execute("""UPDATE activity_definitions SET responsible_user_id = %s, anchor_date = %s, register_id = %s,
                          evidence_text = %s, is_active = true, confirmed_by = %s, confirmed_at = now(),
                          deactivated_at = NULL
                       WHERE id = %s AND NOT is_active""",
                   (int(uid), anchor, reg_id, evidence, D._uid(user), def_id))
        audit.log("activity.confirmed", entity_type="activity_definition", entity_id=def_id,
                  summary=f"Потврдена активност: {d['code'] or ''} {d['title']} ({PERIODICITY[d['periodicity']]})",
                  before={"is_active": False},
                  after={"responsible_user_id": int(uid), "anchor_date": str(anchor) if anchor else None,
                         "register_id": reg_id}, actor=user)
        n = plan(user, def_id=def_id)
    return n


def deactivate(def_id: int, reason: str | None, user) -> int:
    reason = (reason or "").strip()
    if not reason:
        raise Err("Наведете зошто активноста се деактивира.")
    d = get_definition(def_id)
    if not d["is_active"]:
        raise Err("Дефиницијата не е активна.")
    with db.tx():
        db.execute("UPDATE activity_definitions SET is_active = false, deactivated_at = now() WHERE id = %s", (def_id,))
        n = db.execute("""UPDATE activity_tasks SET status = 'cancelled', note = %s, done_by = %s, done_at = now()
                           WHERE definition_id = %s AND status = 'open' AND due_on >= %s""",
                       (f"Деактивирана активност: {reason}", D._uid(user), def_id, timefmt.today()))
        audit.log("activity.deactivated", entity_type="activity_definition", entity_id=def_id,
                  summary=f"Деактивирана активност: {d['title']}. {reason}", after={"cancelled_tasks": n}, actor=user)
    return n


def plan(user=None, def_id: int | None = None, today: dt.date | None = None) -> int:
    """Создава задачи до крајот на тековниот период (и следниот, 30 дена пред крајот). Идемпотентно."""
    today = today or timefmt.today()
    defs = db.fetch_all("SELECT * FROM activity_definitions WHERE is_active AND periodicity <> 'event'"
                        + (" AND id = %s" if def_id else ""), (def_id,) if def_id else None)
    created = 0
    for d in defs:
        end = current_period_end(d["standard"], today)
        if (end - today).days <= 30:
            end = current_period_end(d["standard"], end + dt.timedelta(days=1))
        # Задачите почнуваат од потврдата: минатите рокови не стануваат „задоцнети“ задачи.
        start = max(d["anchor_date"], timefmt.local(d["confirmed_at"]).date())   # датум во Скопје, не на базата
        for due in occurrences(d["periodicity"], d["anchor_date"], start, end):
            if R._off_season(due, d["standard"]):   # GG: нема активности во јули (Боби, прашање 10)
                continue
            created += db.execute("INSERT INTO activity_tasks (definition_id, due_on) VALUES (%s, %s) "
                                  "ON CONFLICT DO NOTHING", (d["id"], due))
    if not def_id:
        audit.log("activity.planned", entity_type="activity_tasks", summary=f"Нови задачи: {created}",
                  actor=user, actor_label=None if user else "систем")
    return created


_planned_on: dt.date | None = None          # кеш во процесот: базата се прашува еднаш дневно
_digest_on: dt.date | None = None           # дневниот преглед се пушта најмногу еднаш дневно по процес
_digest_thread: threading.Thread | None = None


def ensure_planned() -> int:
    """Задачите се продолжуваат сами, најмногу еднаш дневно, при прво отворање на таблата, задачите или
    календарот (без Cron). Советувачкото заклучување спречува две истовремени планирања.
    Дневниот преглед по е-пошта оди во позадина и не зависи од тоа дали планирањето успеало."""
    global _planned_on
    today = timefmt.today()
    if _planned_on == today:
        return 0
    try:
        with db.tx():
            if not db.fetch_val("SELECT pg_try_advisory_xact_lock(hashtext('activities.plan'))"):
                return 0
            if settings_store.get("activities.planned_on") == str(today):
                _planned_on = today
                return 0
            n = plan(None, today=today)
            db.execute("""INSERT INTO settings (key, value) VALUES ('activities.planned_on', %s)
                          ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                       (db.jsonb(str(today)),))
        _planned_on = today
    finally:
        _start_digests(today)
    return n


def _start_digests(today: dt.date) -> None:
    """SMTP никогаш на патот на барањето: посебна нишка со своја врска со базата."""
    global _digest_on, _digest_thread
    if _digest_on == today:
        return
    _digest_on = today
    app = current_app._get_current_object()

    def run():
        from . import mail
        with app.app_context():
            try:
                mail.send_digests(today)
            except Exception as exc:  # нишка во позадина: грешката се запишува и се прикажува
                log.exception("Дневниот преглед по е-пошта не успеа")
                mail._save_last({"sent": 0, "failed": 0, "skipped": f"Грешка: {exc.__class__.__name__}: {exc}"})
            finally:
                db.close_conn()
    _digest_thread = threading.Thread(target=run, name="mail-digest", daemon=True)
    _digest_thread.start()


# ------------------------------------------------------------------ задачи
_TASK_SQL = """
SELECT t.*, d.standard, d.code, d.title, d.level, d.periodicity, d.responsible_user_id, d.drive_url, d.evidence_text,
       d.document_id, d.register_id, u.full_name AS responsible_name, doc.public_id AS doc_public_id,
       rg.name AS register_name, rg.restricted AS register_restricted
  FROM activity_tasks t
  JOIN activity_definitions d ON d.id = t.definition_id
  LEFT JOIN users u ON u.id = d.responsible_user_id
  LEFT JOIN documents doc ON doc.id = d.document_id
  LEFT JOIN registers rg ON rg.id = d.register_id
"""


def tasks_between(start: dt.date, end: dt.date, standard: str | None = None, user_id: int | None = None,
                  open_only: bool = False) -> list[dict]:
    where, p = ["t.due_on BETWEEN %(s)s AND %(e)s"], {"s": start, "e": end}
    if standard:
        where.append("d.standard = %(std)s")
        p["std"] = standard
    if user_id:
        where.append("d.responsible_user_id = %(u)s")
        p["u"] = user_id
    if open_only:
        where.append("t.status = 'open'")
    return db.fetch_all(f"{_TASK_SQL} WHERE {' AND '.join(where)} ORDER BY t.due_on, d.standard, d.title", p)


def task(task_id: int) -> dict:
    t = db.fetch_one(f"{_TASK_SQL} WHERE t.id = %s", (task_id,))
    if not t:
        raise Err("Задачата не постои.")
    return t


def my_groups(user_id: int | None) -> dict:
    today = timefmt.today()
    week_end = today + dt.timedelta(days=6 - today.weekday())
    overdue = [t for t in tasks_between(dt.date(2000, 1, 1), today - dt.timedelta(days=1), user_id=user_id,
                                        open_only=True)]
    soon = tasks_between(today, today + dt.timedelta(days=30), user_id=user_id, open_only=True)
    events = db.fetch_all(
        """SELECT d.*, u.full_name AS responsible_name FROM activity_definitions d
             LEFT JOIN users u ON u.id = d.responsible_user_id
            WHERE d.is_active AND d.periodicity = 'event'""" + (" AND d.responsible_user_id = %s" if user_id else "")
        + " ORDER BY d.standard, d.title", (user_id,) if user_id else None)
    return {"overdue": overdue, "today": [t for t in soon if t["due_on"] == today],
            "week": [t for t in soon if today < t["due_on"] <= week_end],
            "later": [t for t in soon if t["due_on"] > week_end], "events": events}


def open_event_task(def_id: int, user) -> int:
    d = get_definition(def_id)
    if not d["is_active"] or d["periodicity"] != "event":
        raise Err("Задача на настан се отвора само за активна активност „на настан“.")
    with db.tx():
        tid = db.fetch_val("INSERT INTO activity_tasks (definition_id, due_on) VALUES (%s, %s) "
                           "ON CONFLICT DO NOTHING RETURNING id", (def_id, timefmt.today()))
        if not tid:
            raise Err("За оваа активност веќе има задача со денешен рок.")
        audit.log("task.opened", entity_type="activity_task", entity_id=tid,
                  summary=f"Отворена задача на настан: {d['title']}", actor=user)
    return tid


def close_task(task_id: int, form, upload, user, may_close_any: bool, can_restricted: bool) -> None:
    t = task(task_id)
    if t["status"] != "open":
        raise Err("Задачата е веќе затворена.")
    if t["responsible_user_id"] != D._uid(user) and not may_close_any:
        raise Err("Задачата ја затвора одговорниот или Quality Manager.")
    kind = form.get("evidence_kind") or ""
    sha = None
    if kind == "link":
        ref = (form.get("evidence_link") or "").strip()
        if not ref.startswith("https://"):
            raise Err("Доказот мора да е линк што почнува со https:// (на пр. до записот во Drive).")
    elif kind == "record":
        ref = (form.get("evidence_record") or "").strip()
        rec = db.fetch_one("""SELECT x.id, r.restricted FROM register_records x JOIN registers r ON r.id = x.register_id
                               WHERE x.id = %s""", (int(ref),)) if ref.isdigit() else None
        if not rec or (rec["restricted"] and not can_restricted):
            raise Err("Редот од регистарот не постои.")
    elif kind == "file":
        data = upload.read() if upload else b""
        if not data:
            raise Err("Изберете датотека како доказ.")
        ref = (upload.filename or "доказ")[:200]
    else:
        raise Err("Изберете доказ: линк, ред од регистар или датотека. Задача не се затвора без доказ.")
    note = (form.get("note") or "").strip() or None
    with db.tx():
        if kind == "file":
            sha = D.store_file(data, upload.mimetype or "application/octet-stream", user)
        if not db.execute("""UPDATE activity_tasks SET status = 'done', evidence_kind = %s, evidence_ref = %s,
                                 evidence_sha256 = %s, note = %s, done_by = %s, done_at = now()
                              WHERE id = %s AND status = 'open'""",
                          (kind, ref, sha, note, D._uid(user), task_id)):
            raise Err("Задачата е во меѓувреме затворена од друг корисник. Освежете ја страницата.")
        audit.log("task.done", entity_type="activity_task", entity_id=task_id,
                  summary=f"Затворена задача: {t['title']} (рок {timefmt.fmt_date(t['due_on'])})",
                  after={"evidence_kind": kind, "evidence_ref": ref, "sha256": sha, "note": note}, actor=user)


# ------------------------------------------------------------------ известувања и контролна табла
def alerts(user_id: int) -> dict:
    today = timefmt.today()
    row = db.fetch_one(
        """SELECT count(*) FILTER (WHERE t.due_on < %(t)s) AS overdue,
                  count(*) FILTER (WHERE t.due_on BETWEEN %(t)s AND %(soon)s) AS soon
             FROM activity_tasks t JOIN activity_definitions d ON d.id = t.definition_id
            WHERE t.status = 'open' AND d.responsible_user_id = %(u)s""",
        {"t": today, "soon": today + dt.timedelta(days=NOTIFY_DAYS), "u": user_id})
    return {"overdue": row["overdue"] or 0, "soon": row["soon"] or 0, "total": (row["overdue"] or 0) + (row["soon"] or 0)}


def dashboard(can_restricted: bool) -> dict:
    today = timefmt.today()
    p = {"t": today, "y0": dt.date(today.year, 1, 1), "y1": dt.date(today.year, 12, 31),
         "d7": today + dt.timedelta(days=7), "d30": today + dt.timedelta(days=30), "r": can_restricted}
    out = db.fetch_one(
        """SELECT
             (SELECT count(*) FROM documents WHERE status = 'active' AND standard IN ('ifs', 'both')) AS docs_ifs,
             (SELECT count(*) FROM documents WHERE status = 'active' AND standard IN ('globalgap', 'both')) AS docs_gg,
             (SELECT count(*) FROM document_versions v JOIN documents d ON d.id = v.document_id AND d.status = 'active'
               WHERE v.status = 'active' AND v.review_due < %(t)s) AS review_overdue,
             (SELECT count(*) FROM document_versions v JOIN documents d ON d.id = v.document_id AND d.status = 'active'
               WHERE v.status = 'active' AND v.review_due BETWEEN %(t)s AND %(d30)s) AS review_soon,
             (SELECT count(*) FROM activity_tasks WHERE status <> 'cancelled' AND due_on BETWEEN %(y0)s AND %(y1)s) AS planned,
             (SELECT count(*) FROM activity_tasks WHERE status = 'done' AND due_on BETWEEN %(y0)s AND %(y1)s) AS done,
             (SELECT count(*) FROM activity_tasks WHERE status = 'open' AND due_on < %(t)s) AS overdue,
             (SELECT count(*) FROM activity_tasks WHERE status = 'open' AND due_on BETWEEN %(t)s AND %(d7)s) AS next7,
             (SELECT count(*) FROM activity_tasks WHERE status = 'open' AND due_on BETWEEN %(t)s AND %(d30)s) AS next30,
             (SELECT count(*) FROM activity_tasks WHERE status = 'done' AND due_on <= %(t)s) AS due_done,
             (SELECT count(*) FROM activity_tasks WHERE status <> 'cancelled' AND due_on <= %(t)s) AS due_all,
             (SELECT count(*) FROM activity_definitions WHERE NOT is_active AND deactivated_at IS NULL) AS proposals,
             (SELECT min(s.last_synced_at) FROM register_sources s JOIN registers r ON r.id = s.register_id
               WHERE r.mode = 'sync' AND (%(r)s OR NOT r.restricted)) AS registers_synced,
             (SELECT count(*) FROM register_records x JOIN registers r ON r.id = x.register_id
               WHERE x.occurred_on IS NULL AND x.voided_at IS NULL AND (%(r)s OR NOT r.restricted)) AS registers_nodate,
             (SELECT count(*) FROM register_records x JOIN registers r ON r.id = x.register_id
               WHERE r.closed_column IS NOT NULL AND x.closed_value IS NULL AND x.voided_at IS NULL
                 AND (%(r)s OR NOT r.restricted)) AS open_items
        """, p)
    out["realization"] = round(100 * out["due_done"] / out["due_all"]) if out["due_all"] else None
    return out
