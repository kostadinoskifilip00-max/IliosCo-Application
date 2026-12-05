"""ФАЗА 6: лабораториски анализи (точка 19), без AI.

Анализите и резултатите се внесуваат во апликацијата (одговор на Боби, прашање 1б); регистарот I4
останува синхронизиран во Регистри како историја. Оценката ја пресметува базата (тригер) само од
критериум што човек го одобрил, со наведен извор; без него резултатот е „неоценето“.
"""
from __future__ import annotations

import datetime as dt
import io
import re

import psycopg
import xlsxwriter

from . import audit, db, settings_store
from . import doccontrol as D
from .google import GoogleApiError

CATEGORIES = {
    "water": "Вода",
    "soil": "Почва",
    "final_product": "Финален производ",
    "microbiology": "Микробиолошки анализи",
    "swab": "Брисеви и површински контроли",
    "other": "Други анализи",
}
CONFORMITY = {"conforming": "Усогласено", "non_conforming": "Неусогласено", None: "Неоценето"}
_THOUSANDS = r"[1-9][0-9]{0,2}(?:\.[0-9]{3})+"     # 1.000, 12.500 (точка = илјадарки)


def parse_number(text: str) -> str | None:
    """Македонски запис: запирка = децимала, точка пред точно 3 цифри = илјадарки („1.000“ = 1000).
    Само ASCII цифри. Текст („<0,01“, „н.д.“) → None (неоценето); нејасен број → DocError, не се погодува."""
    t = re.sub(r"\s", "", text or "")
    if not re.fullmatch(r"[+-]?[0-9.,]*[0-9][0-9.,]*", t):
        return None
    sign = t[0] if t[0] in "+-" else ""
    body = t.lstrip("+-")
    if re.fullmatch(rf"(?:{_THOUSANDS}|[0-9]+),[0-9]+", body):   # 1.000,5 · 0,5
        return sign + body.replace(".", "").replace(",", ".")
    if re.fullmatch(_THOUSANDS, body):                          # 1.000
        return sign + body.replace(".", "")
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", body):              # 12 · 12.5 · 0.005 (не е група од илјадарки)
        return sign + body
    raise D.DocError(f"Бројот „{text.strip()}“ не е јасен. Пишувајте 1.000 или 1000 за илјада, "
                     "а 0,5 за децимала.")


def _date(value, label: str, required: bool = False) -> dt.date | None:
    if not (value or "").strip():
        if required:
            raise D.DocError(f"Внесете {label}.")
        return None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError as exc:
        raise D.DocError(f"Неважечки датум: {label}.") from exc


# ------------------------------------------------------------------ критериуми
def criteria() -> list[dict]:
    return db.fetch_all(
        """SELECT c.*, cu.email AS created_email, au.email AS approved_email, ru.email AS retired_email
             FROM lab_criteria c
             LEFT JOIN users cu ON cu.id = c.created_by
             LEFT JOIN users au ON au.id = c.approved_by
             LEFT JOIN users ru ON ru.id = c.retired_by
            ORDER BY c.retired_at IS NOT NULL, lower(c.parameter), c.id""")


def create_criterion(form, user) -> int:
    parameter, unit = (form.get("parameter") or "").strip(), (form.get("unit") or "").strip()
    source = (form.get("source_note") or "").strip()
    category = form.get("category") or None
    if not parameter:
        raise D.DocError("Внесете параметар.")
    if not source:
        raise D.DocError("Наведете го изворот на критериумот (пропис, спецификација или план).")
    if category and category not in CATEGORIES:
        raise D.DocError("Непозната категорија.")
    lo, hi = (form.get("min_value") or "").strip(), (form.get("max_value") or "").strip()
    lo_n, hi_n = parse_number(lo), parse_number(hi)
    if (lo and lo_n is None) or (hi and hi_n is None):
        raise D.DocError("Минимумот и максимумот мора да се броеви.")
    if lo_n is None and hi_n is None:
        raise D.DocError("Внесете минимум, максимум или двете.")
    if lo_n is not None and hi_n is not None and float(lo_n) > float(hi_n):
        raise D.DocError("Минимумот е поголем од максимумот.")
    with db.tx():
        cid = db.fetch_val(
            """INSERT INTO lab_criteria (category, parameter, unit, min_value, max_value, source_note, created_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (category, parameter, unit, lo_n, hi_n, source, D._uid(user)))
        audit.log("lab.criterion_created", entity_type="lab_criterion", entity_id=cid,
                  summary=f"{parameter} [{unit or '—'}] {lo or '—'} – {hi or '—'}; извор: {source}",
                  after={"category": category, "parameter": parameter, "unit": unit, "min": lo_n, "max": hi_n,
                         "source_note": source})
    return cid


def approve_criterion(cid: int, user) -> None:
    try:
        _approve_criterion(cid, user)
    except psycopg.errors.UniqueViolation as exc:
        raise D.DocError("За овој параметар, единица и категорија веќе има важечки критериум. "
                         "Прво повлечете го стариот.") from exc


def _approve_criterion(cid: int, user) -> None:
    with db.tx():
        c = db.fetch_one("UPDATE lab_criteria SET approved_by = %s, approved_at = now() "
                         "WHERE id = %s AND approved_at IS NULL RETURNING parameter, unit", (D._uid(user), cid))
        if not c:
            raise D.DocError("Критериумот е веќе одобрен или не постои.")
        _regrade(c)
        audit.log("lab.criterion_approved", entity_type="lab_criterion", entity_id=cid,
                  summary=f"Одобрен критериум: {c['parameter']} [{c['unit'] or '—'}]")


def _regrade(c: dict) -> None:
    """Непотврдените резултати за параметарот повторно се оценуваат (тригерот ја пресметува оценката)."""
    db.execute("""UPDATE lab_results r SET conformity = r.conformity FROM lab_analyses a
                   WHERE a.id = r.analysis_id AND a.confirmed_at IS NULL
                     AND lower(btrim(r.parameter)) = lower(btrim(%s)) AND lower(btrim(r.unit)) = lower(btrim(%s))""",
               (c["parameter"], c["unit"]))


def retire_criterion(cid: int, reason: str | None, user) -> None:
    reason = (reason or "").strip()
    if not reason:
        raise D.DocError("Наведете зошто се повлекува критериумот.")
    with db.tx():
        c = db.fetch_one("""UPDATE lab_criteria SET retired_by = %s, retired_at = now(), retire_reason = %s
                             WHERE id = %s AND approved_at IS NOT NULL AND retired_at IS NULL
                             RETURNING parameter, unit""", (D._uid(user), reason, cid))
        if not c:
            raise D.DocError("Само одобрен, важечки критериум може да се повлече.")
        _regrade(c)
        audit.log("lab.criterion_retired", entity_type="lab_criterion", entity_id=cid,
                  summary=f"Повлечен критериум: {c['parameter']} [{c['unit'] or '—'}]. {reason}")


# ------------------------------------------------------------------ анализи
_LIST_SQL = """
SELECT a.*, cu.email AS created_email, fu.email AS confirmed_email,
       count(r.id) AS n_results,
       count(r.id) FILTER (WHERE r.conformity = 'non_conforming') AS n_bad,
       count(r.id) FILTER (WHERE r.conformity IS NULL) AS n_unrated
  FROM lab_analyses a
  LEFT JOIN lab_results r ON r.analysis_id = a.id
  LEFT JOIN users cu ON cu.id = a.created_by
  LEFT JOIN users fu ON fu.id = a.confirmed_by
"""


def list_analyses(f: dict) -> list[dict]:
    where, params = ["true"], {}
    if f.get("category") in CATEGORIES:
        where.append("a.category = %(category)s")
        params["category"] = f["category"]
    if f.get("year"):
        where.append("extract(year FROM a.sampled_on) = %(year)s")
        params["year"] = f["year"]
    if f.get("from"):
        where.append("a.sampled_on >= %(from)s")
        params["from"] = f["from"]
    if f.get("to"):
        where.append("a.sampled_on <= %(to)s")
        params["to"] = f["to"]
    if f.get("q"):
        where.append("(a.laboratory ILIKE %(q)s OR a.report_no ILIKE %(q)s OR a.subject ILIKE %(q)s)")
        params["q"] = f"%{f['q']}%"
    return db.fetch_all(f"{_LIST_SQL} WHERE {' AND '.join(where)} GROUP BY a.id, cu.email, fu.email "
                        "ORDER BY a.sampled_on DESC, a.id DESC", params)


def get_analysis(aid: int) -> dict | None:
    return db.fetch_one(f"{_LIST_SQL} WHERE a.id = %s GROUP BY a.id, cu.email, fu.email", (aid,))


def results(aid: int) -> list[dict]:
    return db.fetch_all(
        """SELECT r.*, c.min_value, c.max_value, c.source_note
             FROM lab_results r LEFT JOIN lab_criteria c ON c.id = r.criterion_id
            WHERE r.analysis_id = %s ORDER BY r.id""", (aid,))


def create_analysis(form, user, client) -> int:
    category = form.get("category") or ""
    if category not in CATEGORIES:
        raise D.DocError("Изберете категорија.")
    sampled = _date(form.get("sampled_on"), "датум на земање примерок", required=True)
    analysed = _date(form.get("analysed_on"), "датум на анализа")
    if analysed and analysed < sampled:
        raise D.DocError("Датумот на анализа е пред датумот на земање примерок.")
    lab = (form.get("laboratory") or "").strip()
    if not lab:
        raise D.DocError("Внесете лабораторија.")
    meta, digest = None, None
    if (form.get("drive") or "").strip():
        meta = D._drive_file(client, form["drive"])
        try:
            pdf, src, mime = D._fetch_copies(meta, client)
        except GoogleApiError as exc:
            raise D.DocError(f"Извештајот не може да се преземе: {D._google_message(exc)}") from exc
        data, mime = (pdf, D.PDF) if pdf is not None else (src, mime)
    with db.tx():
        if meta:
            digest = D.store_file(data, mime, user)
        aid = db.fetch_val(
            """INSERT INTO lab_analyses (category, subject, sampled_on, analysed_on, laboratory, report_no,
                   drive_file_id, report_name, report_sha256, note, created_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (category, (form.get("subject") or "").strip() or None, sampled, analysed, lab,
             (form.get("report_no") or "").strip() or None, meta and meta["id"], meta and meta.get("name"),
             digest, (form.get("note") or "").strip() or None, D._uid(user)))
        audit.log("lab.analysis_created", entity_type="lab_analysis", entity_id=aid,
                  summary=f"{CATEGORIES[category]}, {sampled:%d.%m.%Y}, {lab}"
                          + (f", извештај {meta.get('name')} (SHA-256 {digest[:12]}…)" if meta else ""),
                  after={"category": category, "sampled_on": sampled.isoformat(), "laboratory": lab,
                         "drive_file_id": meta and meta["id"], "report_sha256": digest})
    return aid


def _open_analysis(aid: int) -> None:
    """Во трансакција: ја заклучува анализата и одбива ако е веќе потврдена."""
    a = db.fetch_one("SELECT confirmed_at FROM lab_analyses WHERE id = %s FOR UPDATE", (aid,))
    if not a:
        raise D.DocError("Анализата не постои.")
    if a["confirmed_at"]:
        raise D.DocError("Анализата е потврдена; резултатите не се менуваат.")


def add_result(aid: int, form, user) -> dict:
    parameter, value = (form.get("parameter") or "").strip(), (form.get("value_text") or "").strip()
    unit = (form.get("unit") or "").strip()
    if not parameter or not value:
        raise D.DocError("Внесете параметар и резултат.")
    with db.tx():
        _open_analysis(aid)
        r = db.fetch_one(
            """INSERT INTO lab_results (analysis_id, parameter, value_text, value_num, unit, created_by)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, conformity, criterion_id""",
            (aid, parameter, value, parse_number(value), unit, D._uid(user)))
        audit.log("lab.result_added", entity_type="lab_analysis", entity_id=aid,
                  summary=f"{parameter} = {value} {unit}".strip() + f" ({CONFORMITY[r['conformity']]})",
                  after={"result_id": r["id"], "parameter": parameter, "value": value, "unit": unit,
                         "criterion_id": r["criterion_id"], "conformity": r["conformity"]})
    return r


def delete_result(aid: int, rid: int, user) -> None:
    with db.tx():
        _open_analysis(aid)
        r = db.fetch_one("DELETE FROM lab_results WHERE id = %s AND analysis_id = %s "
                         "RETURNING parameter, value_text, unit", (rid, aid))
        if not r:
            raise D.DocError("Резултатот не постои.")
        audit.log("lab.result_deleted", entity_type="lab_analysis", entity_id=aid,
                  summary=f"Избришан пред потврдата: {r['parameter']} = {r['value_text']} {r['unit']}".strip(),
                  before=dict(r))


def confirm_analysis(aid: int, user) -> dict:
    """Потврда (Quality Manager): оценките се пресметуваат одново со критериумите важечки сега и се заклучуваат."""
    with db.tx():
        a = db.fetch_one("SELECT confirmed_at FROM lab_analyses WHERE id = %s FOR UPDATE", (aid,))
        if not a:
            raise D.DocError("Анализата не постои.")
        if a["confirmed_at"]:
            raise D.DocError("Анализата е веќе потврдена.")
        if not db.fetch_val("SELECT count(*) FROM lab_results WHERE analysis_id = %s", (aid,)):
            raise D.DocError("Анализата нема ниту еден резултат.")
        db.execute("UPDATE lab_results SET unit = unit WHERE analysis_id = %s", (aid,))   # тригерот повторно оценува
        db.execute("UPDATE lab_analyses SET confirmed_by = %s, confirmed_at = now() WHERE id = %s",
                   (D._uid(user), aid))
        counts = db.fetch_one(
            """SELECT count(*) FILTER (WHERE conformity = 'conforming') AS ok,
                      count(*) FILTER (WHERE conformity = 'non_conforming') AS bad,
                      count(*) FILTER (WHERE conformity IS NULL) AS unrated
                 FROM lab_results WHERE analysis_id = %s""", (aid,))
        audit.log("lab.analysis_confirmed", entity_type="lab_analysis", entity_id=aid,
                  summary=f"Потврдени резултати: усогласени {counts['ok']}, неусогласени {counts['bad']}, "
                          f"неоценети {counts['unrated']}", after=dict(counts))
    return counts


def app_from() -> dt.date:
    """Од 01.01.2027 апликацијата е единственото место за внесување анализи; I4 е историја (ревизорот, Ф6)."""
    return dt.date.fromisoformat(str(settings_store.get("lab.app_from")))


def i4_after_switch(restricted_ok: bool) -> dict:
    """Редови во I4 со датум од преминот наваму: се прикажуваат како предупредување, не се увезуваат.
    Сите регистри I4; ограничените само за корисник со право registers_restricted."""
    since = app_from()
    regs = db.fetch_all("SELECT id, name, mode, date_column, restricted FROM registers WHERE name LIKE 'I4 %%' ORDER BY id")
    hidden = sum(1 for r in regs if r["restricted"] and not restricted_ok)
    regs = [r for r in regs if restricted_ok or not r["restricted"]]
    usable = [r for r in regs if r["mode"] in ("sync", "app") and r["date_column"]]
    if not usable:
        return {"since": since, "reg": regs[0] if regs else None, "rows": None, "hidden": hidden}
    rows = db.fetch_all("""SELECT g.name AS register, rr.sheet_title, rr.row_number, rr.entry_no, rr.occurred_on
                             FROM register_records rr JOIN registers g ON g.id = rr.register_id
                            WHERE rr.register_id = ANY(%s) AND rr.occurred_on >= %s AND rr.voided_at IS NULL
                            ORDER BY rr.occurred_on, g.name, rr.entry_no, rr.sheet_title, rr.row_number""",
                        ([r["id"] for r in usable], since))
    return {"since": since, "reg": usable[0], "rows": rows, "hidden": hidden}


def warnings() -> list[dict]:
    """Резултати надвор од одобрен критериум (предупредување; неусогласеност е Фаза 7)."""
    return db.fetch_all(
        """SELECT r.*, a.category, a.sampled_on, a.subject, a.laboratory, a.confirmed_at, c.min_value, c.max_value
             FROM lab_results r JOIN lab_analyses a ON a.id = r.analysis_id
             JOIN lab_criteria c ON c.id = r.criterion_id
            WHERE r.conformity = 'non_conforming' ORDER BY a.sampled_on DESC, r.id DESC LIMIT 200""")


def parameters() -> list[str]:
    return [r["p"] for r in db.fetch_all(
        "SELECT min(btrim(parameter)) AS p FROM lab_results GROUP BY lower(btrim(parameter)) ORDER BY 1")]


def trend(parameter: str) -> list[dict]:
    return db.fetch_all(
        """SELECT r.*, a.id AS analysis_id, a.category, a.sampled_on, a.subject, a.laboratory, a.confirmed_at,
                  c.min_value, c.max_value
             FROM lab_results r JOIN lab_analyses a ON a.id = r.analysis_id
             LEFT JOIN lab_criteria c ON c.id = r.criterion_id
            WHERE lower(btrim(r.parameter)) = lower(btrim(%s)) ORDER BY a.sampled_on, r.id""", (parameter,))


EXPORT_HEAD = ["Бр.", "Категорија", "Предмет / место", "Датум на примерок", "Датум на анализа", "Лабораторија",
               "Бр. на извештај", "Параметар", "Резултат", "Единица", "Мин.", "Макс.", "Извор на критериум",
               "Оценка", "Потврдено"]


def export_lines(rows: list[dict]) -> list[list]:
    """Анализите и резултатите (филтрирани), еден ред по резултат; исто за Excel и PDF."""
    ids = [r["id"] for r in rows]
    res = db.fetch_all(
        """SELECT r.*, c.min_value, c.max_value, c.source_note FROM lab_results r
             LEFT JOIN lab_criteria c ON c.id = r.criterion_id WHERE r.analysis_id = ANY(%s) ORDER BY r.id""",
        (ids,)) if ids else []
    by = {}
    for r in res:
        by.setdefault(r["analysis_id"], []).append(r)
    return [[a["id"], CATEGORIES[a["category"]], a["subject"] or "", a["sampled_on"].strftime("%d.%m.%Y"),
             a["analysed_on"].strftime("%d.%m.%Y") if a["analysed_on"] else "", a["laboratory"],
             a["report_no"] or "", r and r["parameter"] or "", r and r["value_text"] or "", r and r["unit"] or "",
             "" if not r or r["min_value"] is None else float(r["min_value"]),
             "" if not r or r["max_value"] is None else float(r["max_value"]),
             r and r["source_note"] or "", CONFORMITY[r["conformity"]] if r else "",
             "да" if a["confirmed_at"] else "не"]
            for a in rows for r in by.get(a["id"]) or [None]]


def export_xlsx(rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False})
    ws = wb.add_worksheet("Анализи")
    ws.write_row(0, 0, EXPORT_HEAD, wb.add_format({"bold": True}))
    for n, line in enumerate(export_lines(rows), start=1):
        ws.write_row(n, 0, line)
    wb.close()
    return buf.getvalue()
