"""ФАЗА 8: KPI од реалните записи во апликацијата (точка 22) и Audit Pack (точка 23).

Секој KPI ја има методологијата и изворот на страницата. Без записи вредноста е „нема податоци“,
никогаш измислена бројка (точка 30.13). Ограничените регистри се исклучени за корисник без дозвола.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import os
import re
import statistics
import tempfile
import zipfile

import xlsxwriter
from flask import render_template

from . import audit, db, gg, pdf, security, timefmt
from . import doccontrol as D
from . import laboratory as L
from . import purchasing as P
from . import registers as R

STANDARDS = R.STANDARDS
# код: (назив, методологија, извор, единица, снимка на денешна состојба)
KPIS = {
    "K1": ("Документи во сила со важечки рок за преглед",
           "Документи во сила чиј рок за преглед е денес или подоцна ÷ сите документи во сила.",
           "Контрола на документи (рок за преглед на верзијата во сила)", "%", True),
    "K2": ("Отворени известувања „Промени во Drive“",
           "Број отворени известувања за документи во сила изменети во Drive без нова верзија.",
           "Контрола на документи → Промени во Drive", "број", True),
    "K3": ("Број на неусогласености во периодот",
           "Редови со датум во периодот во регистрите означени за прегледот на CAPA, посебно по регистар.",
           "Регистри со ознака „CAPA преглед“ (Фаза 7)", "број", False),
    "K4": ("Просечно време за затворање CAPA",
           "Просек (и медијана) дена од датумот на настанување до датумот на затворање, за редовите затворени во периодот.",
           "Регистри со ознака „CAPA преглед“ и колона за затворање", "дена", False),
    "K5": ("Ефективно затворени CAPA",
           "Затворени во периодот со „Да“ во колоната за ефективност ÷ затворени во периодот што ја имаат таа колона.",
           "Регистри со ознака „CAPA преглед“ и колона „Ефективност …“", "%", False),
    "K6": ("Отворени и задоцнети CAPA и наоди",
           "Отворени редови (празна колона за затворање) и отворени наоди од интерни проверки; задоцнети = рок пред денес.",
           "Регистри „CAPA преглед“ + наоди од интерни проверки (Фаза 7)", "број", True),
    "K7": ("Неусогласени лабораториски резултати",
           "Резултати оценети „неусогласено“ ÷ сите оценети, за анализите со примерок во периодот.",
           "Лабораторија (Фаза 6); оценка само според одобрен критериум", "%", False),
    "K9": ("Евалуација на добавувачи",
           "Број оценки со датум во периодот и просечен збир на поени (оценката е збир од поени за сите области).",
           "Регистар I3 (Фаза 5, избран во Набавки)", "поени", False),
    "K10": ("Приеми што не се „прифатено“",
            "Приеми во периодот чија „Одлука за прием“ не е „прифатено“ ÷ приеми со пополнета одлука.",
            "Регистар I2, колона „Одлука за прием“ (Фаза 5)", "%", False),
    "K11": ("Реализирани планирани активности",
            "Затворени задачи ÷ задачи со рок во периодот до денес (без откажаните).",
            "Календар и задачи (Фаза 4)", "%", False),
    "K12": ("Задоцнети активности", "Отворени задачи со рок пред денес.", "Календар и задачи (Фаза 4)", "број", True),
    "K14": ("Реализација на интерни проверки",
            "Завршени ÷ планирани интерни проверки со планиран месец во периодот (година или GG сезона).",
            "Интерни проверки (Фаза 7)", "%", False),
    "GG1": ("Дневна проверка на оранжериите",
            "Денови со запис во G2 ÷ денови во сезоната до денес (се очекува секој ден).",
            "Регистар G2 (Фаза 9)", "%", False),
    "GG2": ("Берби по истекот на каренцата",
            "Берби во сезоната без наод за каренца ÷ сите берби во сезоната.", "G6 Откос и Заштита, G4 (Фаза 9)", "%", False),
    "GG3": ("Оправдани одлуки за третман",
            "PPP одлуки со претходно набљудување со достигнат праг ÷ сите одлуки во сезоната.", "G4 (Фаза 9)", "%", False),
}
IFS_ONLY = {"K7"}
GG_ONLY = {"GG1", "GG2", "GG3"}
NOT_COMPUTED = [
    ("K8", "Реализација на план за анализи", "Планот за анализи уште не е внесен како активности во календарот."),
    ("K13", "Реализирани обуки", "Обуките не се дел од фазите 1–9."),
    ("K15", "Одлуки од состаноци затворени во рок", "I32 не е жив регистар (одговор на Боби, прашање 6)."),
]


def method_sha(code: str) -> str:
    name, method, source, unit, _snap = KPIS[code]
    return hashlib.sha256(f"{name}|{method}|{source}|{unit}".encode()).hexdigest()


def codes_for(standard: str) -> list[str]:
    return [c for c in KPIS if not (standard == "ifs" and c in GG_ONLY or standard == "globalgap" and c in IFS_ONLY)]


# ------------------------------------------------------------------ помошни
def _pct(a: int, b: int) -> float | None:
    return round(100.0 * a / b, 1) if b else None


def _months(start: dt.date, end: dt.date) -> list[dt.date]:
    out, d = [], start.replace(day=1)
    while d <= end:
        out.append(d)
        d = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return out


def _series(dates, start: dt.date, end: dt.date) -> list[int]:
    ms = _months(start, end)
    idx = {(m.year, m.month): i for i, m in enumerate(ms)}
    out = [0] * len(ms)
    for d in dates:
        if d and start <= d <= end:
            out[idx[(d.year, d.month)]] += 1
    return out


def _cell(cells, *keys: str) -> str:
    for h, v in cells:
        n = R._norm(h)
        if n.startswith(keys) and str(v or "").strip():
            return str(v).strip()
    return ""


def _has_col(cells, key: str) -> bool:
    return any(R._norm(h).startswith(key) for h, _v in cells)


def _capa_regs(standard: str) -> list[dict]:
    return db.fetch_all("SELECT * FROM registers WHERE capa_view AND standard = %s AND (%s OR NOT restricted) "
                        "ORDER BY name", (standard, security.can("registers_restricted")))


def _rows(reg_ids: list[int]) -> list[dict]:
    return db.fetch_all("SELECT register_id, cells, occurred_on, closed_value FROM register_records "
                        "WHERE register_id = ANY(%s) AND voided_at IS NULL", (reg_ids,)) if reg_ids else []


def _kpi(code: str, value=None, n: int | None = None, detail: str = "", months: list[int] | None = None) -> dict:
    name, method, source, unit, snap = KPIS[code]
    return {"code": code, "name": name, "method": method, "source": source, "unit": unit, "snapshot": snap,
            "value": value, "n": n, "detail": detail, "months": months}


# ------------------------------------------------------------------ пресметка
def compute(standard: str, year: int) -> dict:
    """Сите KPI за стандардот и периодот (IFS: година; GG: сезона од Поставки)."""
    start, end, label = R.period_bounds(standard, year)
    today = timefmt.today()
    out: dict[str, dict] = {}
    std = (standard, "both")

    r = db.fetch_one("""SELECT count(*) AS n, count(*) FILTER (WHERE v.review_due >= %s) AS ok
                          FROM documents d JOIN document_versions v ON v.document_id = d.id AND v.status = 'active'
                         WHERE d.status = 'active' AND d.standard = ANY(%s)""", (today, list(std)))
    out["K1"] = _kpi("K1", _pct(r["ok"], r["n"]), r["n"], f"со истечен рок: {r['n'] - r['ok']}" if r["n"] else "")
    n = db.fetch_val("""SELECT count(*) FROM reconcile_notices x JOIN document_files f ON f.id = x.document_file_id
                          JOIN document_versions v ON v.id = f.document_version_id JOIN documents d ON d.id = v.document_id
                         WHERE x.status = 'open' AND d.status = 'active' AND v.status = 'active'
                           AND d.standard = ANY(%s)""", (list(std),))
    docs = db.fetch_val("SELECT count(*) FROM documents WHERE status = 'active' AND standard = ANY(%s)", (list(std),))
    out["K2"] = _kpi("K2", n if docs else None, docs)

    regs = _capa_regs(standard)
    rows = _rows([g["id"] for g in regs])
    names = {g["id"]: g["name"] for g in regs}
    # Регистар без редови и без успешна синхронизација нема податоци; синхронизиран со 0 редови е вистинска 0.
    synced = {x["register_id"] for x in rows} | {r["register_id"] for r in db.fetch_all(
        "SELECT DISTINCT register_id FROM register_sources WHERE register_id = ANY(%s) "
        "AND last_synced_at IS NOT NULL AND last_error IS NULL", ([g["id"] for g in regs],))}
    in_p = [x for x in rows if x["occurred_on"] and start <= x["occurred_on"] <= end]
    per = {}
    for x in in_p:
        per[names[x["register_id"]]] = per.get(names[x["register_id"]], 0) + 1
    out["K3"] = _kpi("K3", len(in_p) if synced else None, len(in_p),
                     "; ".join(f"{k}: {v}" for k, v in sorted(per.items())),
                     _series([x["occurred_on"] for x in in_p], start, end) if synced else None)
    closed = [(x, R.parse_date(x["closed_value"])) for x in rows if x["closed_value"]]
    closed = [(x, c) for x, c in closed if c and start <= c <= end]
    days = [(c - x["occurred_on"]).days for x, c in closed if x["occurred_on"] and c >= x["occurred_on"]]
    out["K4"] = _kpi("K4", round(statistics.mean(days), 1) if days else None, len(days),
                     f"медијана: {statistics.median(days)}" if days else "")
    eff = [x for x, _c in closed if _has_col(x["cells"], "ефективност")]
    out["K5"] = _kpi("K5", _pct(sum(_cell(x["cells"], "ефективност").lower().startswith("да") for x in eff), len(eff)),
                     len(eff))
    open_rows = [x for x in rows if not x["closed_value"]
                 and next((g for g in regs if g["id"] == x["register_id"]), {}).get("closed_column")]
    late_rows = sum(1 for x in open_rows if (R.parse_date(_cell(x["cells"], "рок")) or dt.date.max) < today)
    f = db.fetch_one("""SELECT count(*) AS n, count(*) FILTER (WHERE x.due_date < %s) AS late FROM audit_findings x
                          JOIN audits a ON a.id = x.audit_id WHERE x.status = 'open' AND a.standard = %s""",
                     (today, standard))
    total_open = len(open_rows) + f["n"]
    out["K6"] = _kpi("K6", total_open if synced or f["n"] else None, total_open,
                     f"задоцнети: {late_rows + f['late']} (регистри: {len(open_rows)}, наоди: {f['n']})")

    if standard == "ifs":
        an = db.fetch_all("SELECT id, sampled_on FROM lab_analyses WHERE confirmed_at IS NOT NULL "
                        "AND sampled_on BETWEEN %s AND %s", (start, end))
        g = db.fetch_one("""SELECT count(*) FILTER (WHERE conformity IS NOT NULL) AS graded,
                                   count(*) FILTER (WHERE conformity = 'non_conforming') AS bad
                              FROM lab_results WHERE analysis_id = ANY(%s)""", ([a["id"] for a in an],))
        out["K7"] = _kpi("K7", _pct(g["bad"], g["graded"]), g["graded"],
                         f"потврдени анализи во периодот: {len(an)}; оценети резултати: {g['graded']}",
                         _series([a["sampled_on"] for a in an], start, end) if an else None)

    scores, unclear = [], 0
    for s in P.suppliers().values():
        for e in s["evals"]:
            if e["date"] and start <= e["date"] <= end and e["score"]:
                try:
                    v = L.parse_number(e["score"])
                except D.DocError:
                    v = None
                if v is not None:
                    scores.append(float(v))
                else:
                    unclear += 1
    out["K9"] = _kpi("K9", round(statistics.mean(scores), 1) if scores else None, len(scores),
                     f"нејасни оценки: {unclear}" if unclear else "")
    rec = P.register_for("receipts")
    dec = [P._cell(x["cells"], "decision") for x in _rows([rec["id"]] if rec else [])
           if x["occurred_on"] and start <= x["occurred_on"] <= end]
    dec = [d for d in dec if d]
    out["K10"] = _kpi("K10", _pct(sum(not P.norm(d).startswith("прифат") for d in dec), len(dec)), len(dec))

    t = db.fetch_all("""SELECT t.due_on, t.status FROM activity_tasks t JOIN activity_definitions d ON d.id = t.definition_id
                         WHERE d.standard = %s AND t.status <> 'cancelled' AND t.due_on BETWEEN %s AND %s""",
                     (standard, start, min(end, today)))
    out["K11"] = _kpi("K11", _pct(sum(x["status"] == "done" for x in t), len(t)), len(t), "",
                      _series([x["due_on"] for x in t if x["status"] == "done"], start, end) if t else None)
    late = db.fetch_val("""SELECT count(*) FROM activity_tasks t JOIN activity_definitions d ON d.id = t.definition_id
                            WHERE d.standard = %s AND t.status = 'open' AND t.due_on < %s""", (standard, today))
    has_def = db.fetch_val("SELECT count(*) FROM activity_definitions WHERE standard = %s AND is_active", (standard,))
    out["K12"] = _kpi("K12", late if has_def else None, has_def)
    a = db.fetch_one("""SELECT count(*) AS n, count(*) FILTER (WHERE status = 'completed') AS done FROM audits
                         WHERE kind = 'internal_audit' AND standard = %s
                           AND make_date(year, planned_month, 1) BETWEEN %s AND %s""", (standard, start, end))
    out["K14"] = _kpi("K14", _pct(a["done"], a["n"]), a["n"])

    if standard == "globalgap":
        rec_gg = gg.records()
        k = gg.kpis(rec_gg, year, gg.controls(rec_gg))
        # Сезона без ниту еден запис во G2 (пред синхронизацијата) е „нема податоци“, не 0 %.
        out["GG1"] = _kpi("GG1", k["daily_pct"] if k["checked_days"] else None, k["days"],
                          f"денови со запис: {k['checked_days']}")
        out["GG2"] = _kpi("GG2", k["phi_ok"], k["harvests"])
        out["GG3"] = _kpi("GG3", k["justified"], k["decisions"])
    return {"label": label, "start": start, "end": end, "months": _months(start, end), "kpis": out}


# ------------------------------------------------------------------ цели и потврда на методологијата
def targets(standard: str, year: int) -> dict[str, dict]:
    return {r["code"]: r for r in db.fetch_all(
        """SELECT DISTINCT ON (code) * FROM kpi_targets WHERE standard = %s AND year = %s
            ORDER BY code, id DESC""", (standard, year))}


def confirmations() -> dict[str, dict]:
    rows = db.fetch_all("""SELECT DISTINCT ON (c.code) c.*, u.email FROM kpi_confirmations c
                             JOIN users u ON u.id = c.confirmed_by ORDER BY c.code, c.id DESC""")
    return {r["code"]: r for r in rows if r["code"] in KPIS and r["method_sha256"] == method_sha(r["code"])}


def set_target(form, user) -> None:
    code, standard = form.get("code"), form.get("standard")
    if code not in KPIS or standard not in STANDARDS:
        raise D.DocError("Непознат KPI или стандард.")
    year = form.get("year", "")
    if not re.fullmatch(r"20\d\d", year):
        raise D.DocError("Годината не е важечка.")
    raw = (form.get("target") or "").strip()
    try:
        value = L.parse_number(raw)
    except D.DocError:
        value = None
    if value is None:
        raise D.DocError("Целта мора да биде број.")
    direction = form.get("direction")
    if direction not in ("min", "max"):
        raise D.DocError("Изберете дали целта е најмалку или најмногу.")
    with db.tx():
        db.execute("INSERT INTO kpi_targets (code, standard, year, target, direction, set_by) VALUES (%s, %s, %s, %s, %s, %s)",
                   (code, standard, int(year), value, direction, user["id"]))
        audit.log("kpi.target_set", entity_type="kpi", entity_id=code,
                  summary=f"{code} {STANDARDS[standard]} {year}: {'≥' if direction == 'min' else '≤'} {raw}",
                  after={"code": code, "standard": standard, "year": int(year), "target": value, "direction": direction})


def confirm_method(code: str | None, user) -> None:
    if code not in KPIS:
        raise D.DocError("Непознат KPI.")
    with db.tx():
        db.execute("INSERT INTO kpi_confirmations (code, method_sha256, confirmed_by) VALUES (%s, %s, %s)",
                   (code, method_sha(code), user["id"]))
        audit.log("kpi.method_confirmed", entity_type="kpi", entity_id=code, summary=f"{code}: {KPIS[code][1]}")


def to_xlsx(res: dict, prev: dict | None, standard: str) -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False})
    ws = wb.add_worksheet("KPI")
    ws.write_row(0, 0, ["Код", "KPI", f"{STANDARDS[standard]} {res['label']}", "Претходен период", "Единица",
                        "Записи", "Детали", "Методологија", "Извор"], wb.add_format({"bold": True}))
    for i, k in enumerate(res["kpis"].values(), start=1):
        p = None if k["snapshot"] or not prev else prev["kpis"].get(k["code"], {}).get("value")
        ws.write_row(i, 0, [k["code"], k["name"], "нема податоци" if k["value"] is None else k["value"],
                            "" if p is None else p, k["unit"], "" if k["n"] is None else k["n"], k["detail"],
                            k["method"], k["source"]])
    wb.close()
    return buf.getvalue()


def _num(v) -> str:
    """Како на страницата: „нема податоци“, децимала со запирка, илјадарки со точка."""
    if v is None:
        return "нема податоци"
    return f"{v:.1f}".replace(".", ",") if isinstance(v, float) else timefmt.fmt_int(v)


def to_pdf(res: dict, prev: dict | None, standard: str, user) -> pdf.Doc:
    d = pdf.Doc(f"KPI — {STANDARDS[standard]} {res['label']}", user, landscape=True)
    if not security.can("registers_restricted"):
        d.para("Регистрите со ограничен пристап не се вклучени во пресметката.")
    rows = []
    for k in res["kpis"].values():
        p = None if k["snapshot"] or not prev else prev["kpis"].get(k["code"], {}).get("value")
        unit = f" {k['unit']}" if k["unit"] else ""
        rows.append([k["code"], k["name"] + (f"\n{k['detail']}" if k["detail"] else ""),
                     _num(k["value"]) + (unit if k["value"] is not None else ""),
                     "—" if k["snapshot"] else _num(p) + (unit if p is not None else ""),
                     "" if k["n"] is None else timefmt.fmt_int(k["n"]), k["method"], k["source"]])
    d.table(["Код", "KPI", res["label"], "Претходен период", "Записи", "Методологија", "Извор"], rows,
            widths=(12, 55, 24, 24, 15, 87, 60))
    return d


# ------------------------------------------------------------------ Audit Pack (точка 23)
def _safe(name: str) -> str:
    return re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", name).strip(" .")[:120] or "датотека"


def _stored(sha: str | None) -> dict | None:
    return db.fetch_one("SELECT sha256, mime_type, size_bytes, content FROM stored_files WHERE sha256 = %s",
                        (sha,)) if sha else None


def build_pack(standard: str, year: int, process: str, user) -> tuple[str, str]:
    """ZIP: индекс (Excel + HTML за печатење) + замрзнати копии + регистри + лабораторија + наоди.
    Индексот е и во index.pdf (fpdf2).
    ZIP-от се пишува во привремена датотека, а копиите се читаат од базата една по една, за меморијата
    да остане околу една датотека. Враќа (име за преземање, патека до привремената датотека)."""
    if standard not in STANDARDS:
        raise D.DocError("Непознат стандард.")
    start, end, label = R.period_bounds(standard, year)
    can_r = security.can("registers_restricted")
    proc = (process or "").strip()
    like = "%" + proc.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    entries, names = [], set()
    fd, tmp_path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as z:

            def add(section: str, title: str, path: str | None, data: bytes | None, sha: str | None,
                    link: str = "", note: str = ""):
                if path and data is not None:
                    base, n = path, 2
                    while path in names:
                        path = f"{base.rsplit('.', 1)[0]} ({n}).{base.rsplit('.', 1)[-1]}"
                        n += 1
                    names.add(path)
                    z.writestr(path, data)
                entries.append({"section": section, "title": title, "path": path or "", "sha": sha or "",
                                "size": len(data) if data is not None else None, "link": link, "note": note})

            def add_stored(section, title, path, sha, link=""):
                s = _stored(sha)          # една копија во меморија во даден момент
                if s:
                    add(section, title, path(s), bytes(s["content"]), s["sha256"], link)
                return bool(s)

            vers = db.fetch_all(
                """SELECT d.public_id, d.original_code, d.title, v.version_label, v.status, v.effective_from,
                          v.effective_to, f.file_name, f.web_view_link, f.path_snapshot, f.frozen_pdf_sha256,
                          f.frozen_source_sha256
                     FROM documents d JOIN document_versions v ON v.document_id = d.id
                     JOIN document_files f ON f.document_version_id = v.id
                    WHERE d.standard = ANY(%s) AND v.effective_from IS NOT NULL AND v.effective_from <= %s
                      AND (v.effective_to IS NULL OR v.effective_to >= %s)
                      AND v.status IN ('active', 'superseded', 'withdrawn')
                      AND (%s = '' OR f.path_snapshot ILIKE %s OR d.title ILIKE %s)
                    ORDER BY d.public_id, v.effective_from""",
                ([standard, "both"], end, start, proc, like, like))
            for v in vers:
                # Состојба на крајот од периодот, не денешната.
                in_force = v["effective_to"] is None or v["effective_to"] >= end
                section = "Документи во сила" if in_force else "Историски верзии"
                title = f"{v['public_id']} {v['original_code'] or ''} {v['title']} (в. {v['version_label']})" \
                    .replace("  ", " ")
                got = False
                for sha, kind in ((v["frozen_pdf_sha256"], "pdf"), (v["frozen_source_sha256"], "src")):
                    got |= add_stored(
                        section, title,
                        lambda s, kind=kind, v=v: f"dokumenti/{_safe(v['public_id'] + ' ' + v['title'])} - "
                        f"{_safe(v['version_label'])}{'' if kind == 'pdf' else ' (original)'}."
                        f"{'pdf' if s['mime_type'] == 'application/pdf' else D.file_extension(s['mime_type'])}",
                        sha, v["web_view_link"] or "")
                if not got:
                    add(section, title, None, None, None, v["web_view_link"] or "",
                        "нема замрзната копија — само линк до Drive")
            for d in db.fetch_all("SELECT public_id, original_code, title FROM documents WHERE status = 'active' "
                                  "AND standard IS NULL ORDER BY public_id"):
                add("Документи без стандард", f"{d['public_id']} {d['original_code'] or ''} {d['title']}"
                    .replace("  ", " "), None, None, None, note="без стандард — не е во пакетот; доделете стандард")

            regs = db.fetch_all("SELECT * FROM registers WHERE standard = %s AND mode IN ('sync', 'app') "
                                "AND (%s OR NOT restricted) ORDER BY name", (standard, can_r))
            period = db.fetch_one("SELECT * FROM periods WHERE standard = %s AND start_date = %s", (standard, start))
            for g in regs:
                frozen = db.fetch_one("SELECT * FROM register_period_files WHERE period_id = %s AND register_id = %s",
                                      (period["id"], g["id"])) if period else None
                if frozen and add_stored("Регистри", f"{g['name']} — затворен период {label}",
                                         lambda s, g=g: f"registri/{_safe(g['name'])} {_safe(label)}.xlsx",
                                         frozen["sha256"]):
                    entries[-1]["note"] = f"замрзната копија, {frozen['row_count']} редови"
                # Редовите од периодот што не се во замрзнатата копија: отворени при затворањето,
                # подоцна пристигнати или изменети по затворањето (точка 30.10).
                rows = [r for r in R.records(g, {"from": start, "to": end})
                        if not (period and r["period_id"] == period["id"])]
                if not rows:
                    if period and not frozen:
                        add("Регистри", f"{g['name']} — {label}", None, None, None,
                            note="затворен период, без замрзнати редови")
                    continue
                data = R.to_xlsx(g, rows)
                if period:
                    path = f"registri/{_safe(g['name'])} {_safe(label)} (otvoreni i podocnezni).xlsx"
                    note = ("" if frozen else "затворен период, без замрзнати редови; ") + \
                        f"редови надвор од замрзнатата копија: {len(rows)} (отворени при затворањето, " \
                        "подоцна пристигнати или изменети по затворањето)"
                else:
                    path = f"registri/{_safe(g['name'])} {_safe(label)} (nezatvoren).xlsx"
                    note = f"незатворен период: тековни синхронизирани редови ({len(rows)})"
                add("Регистри", f"{g['name']} — {label}", path, data, hashlib.sha256(data).hexdigest(), note=note)
            if not can_r and db.fetch_val("SELECT count(*) FROM registers WHERE standard = %s AND restricted",
                                          (standard,)):
                add("Регистри", "Ограничените регистри не се вклучени (немате дозвола)", None, None, None)

            if standard == "ifs":
                an = L.list_analyses({"from": start, "to": end})
                if an:
                    data = L.export_xlsx(an)
                    add("Лабораторија", f"Анализи и резултати {label} ({len(an)})",
                        f"laboratorija/analizi {_safe(label)}.xlsx", data, hashlib.sha256(data).hexdigest())
                for x in an:
                    add_stored("Лабораторија", f"Извештај {x['report_no'] or x['id']} ({x['laboratory']})",
                               lambda s, x=x: f"laboratorija/{_safe(str(x['report_no'] or x['id']))}."
                               f"{D.file_extension(s['mime_type'])}", x["report_sha256"])

            findings = db.fetch_all(
                """SELECT x.*, a.area, a.status AS audit_status FROM audit_findings x JOIN audits a ON a.id = x.audit_id
                    WHERE a.standard = %s AND make_date(a.year, a.planned_month, 1) BETWEEN %s AND %s
                    ORDER BY x.public_id""", (standard, start, end))
            for x in findings:
                add("Интерни проверки — наоди", f"{x['public_id']} [{x['classification']}] {x['description']}",
                    None, None, None, note=f"статус: {x['status']}; NC/CAPA: {x['nc_ref'] or '—'}")
            run = db.fetch_one("SELECT id FROM discovery_runs WHERE status = 'completed' ORDER BY id DESC LIMIT 1")
            prefix = "IFS Food" if standard == "ifs" else "GLOBALG.A.P"
            for x in db.fetch_all(
                    """SELECT name, path, web_view_link FROM discovery_items WHERE run_id = %s AND kind <> 'folder'
                        AND path LIKE %s AND (path LIKE '%%ревизија%%' OR path LIKE '%%РЕВИЗИЈА%%') ORDER BY path""",
                    (run["id"] if run else 0, f"%{prefix}%")):
                add("Надворешни аудити (Drive)", x["name"], None, None, None, x["web_view_link"] or "",
                    f"{x['path']} — без датум, не е филтрирано по период")

            sel = f"{STANDARDS[standard]} {label}" + (f", процес „{proc}“" if proc else "")
            gen = timefmt.fmt_datetime(dt.datetime.now(dt.UTC))
            buf = io.BytesIO()
            wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False})
            ws = wb.add_worksheet("Индекс")
            ws.write_row(0, 0, ["Дел", "Наслов", "Датотека во пакетот", "SHA-256", "Големина (B)", "Линк до Drive",
                                "Забелешка"], wb.add_format({"bold": True}))
            for i, e in enumerate(entries, start=1):
                ws.write_row(i, 0, [e["section"], e["title"], e["path"], e["sha"],
                                    "" if e["size"] is None else e["size"], e["link"], e["note"]])
            wb.close()
            z.writestr("index.xlsx", buf.getvalue())
            z.writestr("index.html", render_template("kpi/pack_index.html", entries=entries, selection=sel,
                                                     generated=gen, user=user, restricted=can_r).encode())
            d = pdf.Doc(f"Audit Pack — {sel}", user, landscape=True)
            if not can_r:
                d.para("Регистрите со ограничен пристап не се вклучени во пакетот.")
            d.table(["Дел", "Наслов", "Датотека во пакетот", "Големина (B)", "SHA-256", "Забелешка"],
                    [[e["section"], e["title"], e["path"], "" if e["size"] is None else timefmt.fmt_int(e["size"]),
                      e["sha"], e["note"]] for e in entries], widths=(35, 60, 60, 20, 50, 52), size=7)
            d.para("Линковите до Drive се во index.xlsx и index.html.", size=8)
            z.writestr("index.pdf", d.bytes())
        h = hashlib.sha256()
        with open(tmp_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        audit.log("audit_pack.built", entity_type="audit_pack", summary=f"Audit Pack: {sel}; датотеки: {len(names) + 3}",
                  after={"standard": standard, "year": year, "process": proc, "files": len(names) + 3,
                         "entries": len(entries), "zip_sha256": h.hexdigest(), "restricted_included": can_r})
    except BaseException:
        os.unlink(tmp_path)
        raise
    return f"Audit-Pack {STANDARDS[standard]} {label}.zip", tmp_path
