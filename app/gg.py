"""ФАЗА 9: GlobalG.A.P. — парцели, култури, контроли и GG KPI врз синхронизираните регистри.

Сè се чита од регистрите од Фаза 3 (само читање од Drive). Контролите само пријавуваат;
неусогласеност и CAPA се отвораат во Фаза 7 (точка 30.12). Контролни точки, каренци и
препарати не се измислуваат: доаѓаат од записите и од табот P&Cs. Официјален документ за стандардот
не постои; табот P&Cs се ажурира со плановите пред ревизија (ревизорот, Ф9, 02.12.2026).
"""
from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

import psycopg

from . import audit, db, settings_store, timefmt
from . import doccontrol as D
from . import laboratory as L
from . import registers as R
from .discovery import analysis as A

_G6 = R._GG + "Евиденција/ЕВИДЕНЦИСКИ ЛИСТИ - ГЛОБАЛ ГАП.xlsx"
_CHECK = "GLOBALG.A.P/02_ИМПЛЕМЕНТАЦИЈА/ЗАПИСНИЦИ/Интерна_Проверка/"
# Записите ќе почнат да се водат во G6 (одговор 3); колоната за датум е одредена однапред.
SEED = [
    ("G6 Откос (берба)", "globalgap", False, "Датум на берба", [(_G6, ["ЗАПИС ЗА ОТКОС"])]),
    ("G6 Подготовка на почва", "globalgap", False, "Датум", [(_G6, ["Подготвка на почва"])]),
    ("G6 Садење", "globalgap", False, "Датум", [(_G6, ["Садење"])]),
    ("G6 Прихрана", "globalgap", False, "Датум", [(_G6, ["Прихрана"])]),
    ("G6 Заштита", "globalgap", False, "Датум", [(_G6, ["заштита"])]),
    ("G6 Наводнување", "globalgap", False, "Датум", [(_G6, ["Наводнување"])]),
    ("G6 Продажба", "globalgap", False, "Датум на испорака", [(_G6, ["ЗАПИС - Продажба"])]),
    ("G7 Листа на препарати", "globalgap", False, "nodate", [(R._GG + "Евиденција/Листа на препарати.xlsx", ["Sheet1"])]),
    ("GG контролни точки IFA v6 Smart (P&Cs)", "globalgap", False, "nodate",
     [(_CHECK + "Интерна проверка Глобал ГАП 2026.xlsx", ["P&Cs"])]),
    ("GRASP контролни точки (P&Cs)", "globalgap", False, "nodate",
     [(_CHECK + "Интерна проверка ГРАСП 2026.xlsx", ["P&amp;Cs"])]),
]

# Улога на табот (нормализиран наслов на табот) → вид запис. Насловите се од Drive на ILIOS.
ROLES = {"запис за откос": "harvest", "садење": "planting", "прихрана": "fertilization", "заштита": "protection",
         "наводнување": "irrigation", "запис - продажба": "sales", "набљудување": "observation",
         "ppp одлука": "ppp_decision", "дневна проверка": "daily_check", "p&cs": "pcs", "p&amp;cs": "pcs"}
FINDINGS = {
    "phi": "Берба пред истекот на каренцата",
    "phi_unknown": "Третман без каренца или датум: каренцата не може да се провери",
    "justification": "Третман без набљудување со достигнат праг",
    "product": "Препарат што го нема во листата на препарати или не е регистриран",
    "lot": "Следливост по лот",
    "temperature": "Температура при берба над 4°C",
    "sector": "Сектор што го нема во шифрарникот на парцели",
    "no_sector": "Третман без сектор: каренцата не може да се провери",
    "obs_no_date": "Набљудување без датум: не може да оправда одлука",
}


def _n(v) -> str:
    return A.normalize_text(str(v or ""))


def _yes(v) -> bool:
    return _n(v).startswith("да")


def _num(v) -> float | None:
    """Истиот строг парсер како во лабораторијата; „nan“, текст и нејасен број → None (контролата го пријавува)."""
    try:
        n = L.parse_number(str(v or ""))
    except D.DocError:
        return None
    return float(n) if n is not None else None


def records() -> dict[str, list[dict]]:
    """GG записите по улога; секој ред: полиња по нормализирано име на колона + потекло."""
    out = defaultdict(list)
    for r in db.fetch_all(
            """SELECT x.cells, x.occurred_on, x.sheet_title, x.row_number, x.entry_no,
                      COALESCE(s.file_name, s0.file_name, '') AS file_name, g.name AS register
                 FROM register_records x LEFT JOIN register_sources s ON s.id = x.source_id
                 JOIN registers g ON g.id = x.register_id
                 LEFT JOIN LATERAL (SELECT file_name FROM register_sources WHERE register_id = g.id
                                     ORDER BY id LIMIT 1) s0 ON true
                WHERE g.standard = 'globalgap' AND NOT g.restricted AND x.voided_at IS NULL
                ORDER BY x.occurred_on NULLS LAST, x.id"""):
        role = "products" if "листа на препарати" in _n(r["file_name"]) else ROLES.get(_n(r["sheet_title"] or ""))
        if role:
            f = {_n(h): v for h, v in r["cells"]}
            # Со датотеката: трите копии на G1–G4 се различни записи (одговор 4) и не смеат да се спојат.
            f["_ref"] = (f"{r['register']}, {r['file_name']}, „{r['sheet_title'].strip()}“ ред {r['row_number']}"
                         if r["row_number"] is not None else f"{r['register']}, запис бр. {r['entry_no']}")
            f["_date"] = r["occurred_on"]
            f["_file"] = r["file_name"]
            out[role].append(f)
    return out


def _date(f: dict, *cols: str) -> dt.date | None:
    for c in cols:
        d = R.parse_date(f.get(_n(c)))
        if d:
            return d
    return None


def season_of(d: dt.date) -> int:
    start = settings_store.get("periods.gg_start_month")
    if not start:
        raise R.Err("Сезоната за GlobalG.A.P. не е поставена. Внесете го првиот месец на сезоната во Поставки.")
    return d.year if d.month >= int(start) else d.year - 1


# ------------------------------------------------------------------ шифрарник на парцели
def plots(active_only: bool = False) -> list[dict]:
    return db.fetch_all("SELECT * FROM gg_plots" + (" WHERE active" if active_only else "")
                        + " ORDER BY location, module, sector, subsector")


def add_plot(form, user) -> int:
    vals = {k: (form.get(k) or "").strip() or None for k in ("location", "module", "sector", "subsector")}
    if not vals["sector"]:
        raise D.DocError("Секторот е задолжителен.")
    try:
        with db.tx():
            pid = db.fetch_val("""INSERT INTO gg_plots (location, module, sector, subsector, created_by)
                                  VALUES (%(location)s, %(module)s, %(sector)s, %(subsector)s, %(uid)s) RETURNING id""",
                               {**vals, "uid": D._uid(user)})
            audit.log("gg.plot_added", entity_type="gg_plot", entity_id=pid,
                      summary=" / ".join(v for v in vals.values() if v), after=vals)
    except psycopg.errors.UniqueViolation as exc:
        raise D.DocError("Оваа парцела веќе постои во шифрарникот.") from exc
    return pid


def toggle_plot(plot_id: int, user) -> None:
    with db.tx():
        p = db.fetch_one("UPDATE gg_plots SET active = NOT active WHERE id = %s RETURNING *", (plot_id,))
        if not p:
            raise D.DocError("Парцелата не постои.")
        audit.log("gg.plot_toggled", entity_type="gg_plot", entity_id=plot_id,
                  summary=f"{p['sector']}: {'активна' if p['active'] else 'неактивна'}",
                  before={"active": not p["active"]}, after={"active": p["active"]})


def _sector(a: dict) -> str:
    return _n(a.get("сектор") or a.get("сектор (од каде е откосен)"))


def _same_plot(a: dict, b: dict) -> bool:
    """Ист сектор; модулот се споредува само кога е пополнет на двете места."""
    sa, sb = _sector(a), _n(b.get("сектор"))
    ma, mb = _n(a.get("модул")), _n(b.get("модул"))
    return bool(sa) and sa == sb and (not ma or not mb or ma == mb)


# ------------------------------------------------------------------ контроли
def _allowed(t: dict) -> dt.date | None:
    """Прв дозволен ден за берба по третманот: најдоцниот од запишаните датуми и датум + каренца."""
    cands = [_date(t, "Датум на дозволена берба", "Следна дозволена берба", "Следна можна берба")]
    banned = _date(t, "Берба (косење) забранета до")
    cands.append(banned + dt.timedelta(days=1) if banned else None)
    applied, phi = _date(t, "Датум на апликација", "Датум"), _num(t.get(_n("Каренца (денови)")))
    cands.append(applied + dt.timedelta(days=int(phi)) if applied and phi is not None else None)
    cands = [c for c in cands if c]
    return max(cands) if cands else None


def controls(rec: dict[str, list[dict]]) -> list[dict]:
    found = []

    def add(kind, f, detail):
        found.append({"kind": kind, "title": FINDINGS[kind], "detail": detail, "ref": f["_ref"]})

    # Третманите по сектор, со датумите пресметани еднаш: бербата се споредува само со својот сектор.
    by_sector: dict[str, list[tuple]] = defaultdict(list)
    for t in rec["fertilization"] + rec["protection"] + rec["ppp_decision"]:
        td, allowed = _date(t, "Датум на апликација", "Датум"), _allowed(t)
        if not allowed or not td:
            add("phi_unknown", t, "Нема датум на третман или каренца/дозволен датум за берба.")
        elif not _n(t.get("сектор")):
            add("no_sector", t, "Третманот нема сектор, па не може да се спореди со бербите.")
        else:
            by_sector[_n(t.get("сектор"))].append((t, td, allowed))
    for h in rec["harvest"]:
        hd = _date(h, "Датум на берба")
        if not hd:
            continue
        for t, td, allowed in by_sector.get(_sector(h), ()):
            if td <= hd < allowed and _same_plot(h, t):
                product = t.get(_n("Препарат")) or t.get(_n("Применет PPP (производ)")) or t.get(_n("Назив на производ"))
                add("phi", h, f"Берба на {hd:%d.%m.%Y}; по третманот „{product or '—'}“ од {td:%d.%m.%Y} "
                              f"бербата е дозволена од {allowed:%d.%m.%Y} ({t['_ref']}).")
        if _n(h.get(_n("Температура ≤4°C (ДА/НЕ)"))) == "не":
            add("temperature", h, f"Берба на {hd:%d.%m.%Y}: температурата не е ≤4°C.")
    for o in rec["observation"]:
        o["_obs_date"] = o["_date"] or _date(o, "Датум")
        if not o["_obs_date"]:
            add("obs_no_date", o, "Набљудувањето нема датум.")
    for d in rec["ppp_decision"]:
        dd = _date(d, "Датум на апликација", "Датум")
        ok = dd and any(_yes(o.get(_n("Достигнат праг (Да/Не)"))) and _same_plot(d, o)
                        and o["_obs_date"] and o["_obs_date"] <= dd
                        and (not _n(o.get("култура")) or not _n(d.get("култура")) or _n(o.get("култура")) == _n(d.get("култура")))
                        for o in rec["observation"])
        if not ok:
            add("justification", d, "Нема набљудување за истиот сектор и култура со „Достигнат праг = Да“ пред одлуката.")
    if rec["products"]:
        names = {_n(p.get("products")) for p in rec["products"]} - {""}
        actives = {_n(p.get(_n("АКТИВНА СУПСТАНВА"))) for p in rec["products"]} - {""}
        unreg = {_n(p.get("products")) for p in rec["products"]
                 if _n(p.get(_n("РЕГИСТРИРАНО ВО МКД /ЕУ"))) in ("", "не")}
        for t in rec["protection"] + rec["ppp_decision"]:
            product = _n(t.get(_n("Препарат")) or t.get(_n("Применет PPP (производ)")))
            active = _n(t.get(_n("Активна материја")))
            if not product and not active:
                continue
            if product not in names and active not in actives:
                add("product", t, f"„{product or active}“ го нема во листата на препарати.")
            elif product in unreg:
                add("product", t, f"„{product}“ нема ознака за регистрација во МКД/ЕУ во листата на препарати.")
    lots = {_n(h.get("лот")) for h in rec["harvest"]} - {""}
    for h in rec["harvest"]:
        if not _n(h.get("сектор")):
            add("lot", h, "Откос без сектор: лотот не може да се следи до парцелата.")
    for s in rec["sales"]:
        lot = _n(s.get("лот"))
        if not lot:
            add("lot", s, "Испорака без лот.")
        elif lot not in lots:
            add("lot", s, f"Лотот „{s.get('лот')}“ нема запис за откос.")
    known = [{"сектор": p["sector"], "модул": p["module"]} for p in plots(active_only=True)]
    if known:
        for role in ("harvest", "planting", "fertilization", "protection", "irrigation", "observation", "ppp_decision"):
            for f in rec[role]:
                if _n(f.get("сектор")) and not any(_same_plot(f, p) for p in known):
                    add("sector", f, f"Секторот „{f.get('сектор')}“ го нема во шифрарникот.")
    return found


# ------------------------------------------------------------------ култури и KPI по сезона
def crops(rec: dict[str, list[dict]]) -> list[dict]:
    """Култура по сектор и сезона, изведена од табот „Садење“ (одговор 5)."""
    out: dict[tuple, dict] = {}
    for p in rec["planting"]:
        d = _date(p, "Датум")
        culture = p.get(_n("Култура (рукола/спанаќ/радичио)")) or p.get("култура")
        if not d or not _n(p.get("сектор")) or not _n(culture):
            continue
        key = (season_of(d), _n(p.get("модул")), _n(p.get("сектор")), _n(culture))
        c = out.setdefault(key, {"season": key[0], "module": p.get("модул"), "sector": p.get("сектор"),
                                 "culture": culture, "first": d, "plantings": 0, "last_harvest": None})
        c["first"], c["plantings"] = min(c["first"], d), c["plantings"] + 1
    for h in rec["harvest"]:
        d = _date(h, "Датум на берба")
        for c in out.values():
            if d and season_of(d) == c["season"] and _same_plot(h, {"сектор": c["sector"], "модул": c["module"]}):
                c["last_harvest"] = max(filter(None, (c["last_harvest"], d)))
    return sorted(out.values(), key=lambda c: (-c["season"], _n(c["sector"]), _n(c["culture"])))


def kpis(rec: dict[str, list[dict]], season: int, found: list[dict]) -> dict:
    start, end, label = R.period_bounds("globalgap", season)

    def ins(f, *cols):
        d = _date(f, *cols)
        return d and start <= d <= end
    harvests = [h for h in rec["harvest"] if ins(h, "Датум на берба")]
    phi_bad = {f["ref"] for f in found if f["kind"] == "phi"}
    decisions = [d for d in rec["ppp_decision"] if ins(d, "Датум на апликација", "Датум")]
    unjust = {f["ref"] for f in found if f["kind"] == "justification"}
    per_plot = Counter((t.get("сектор") or "—", t.get("култура") or "—") for t in rec["protection"] + rec["ppp_decision"]
                       if ins(t, "Датум на апликација", "Датум"))
    water = defaultdict(float)
    for w in rec["irrigation"]:
        m3 = _num(w.get(_n("Количина вода (m3)")))
        if ins(w, "Датум") and m3 is not None:
            water[w.get("сектор") or "—"] += m3
    # Дневната проверка се очекува секој ден во сезоната (одговор 8: сите денови).
    last = min(end, timefmt.today())
    days = (last - start).days + 1 if last >= start else 0
    checked = {f["_date"] for f in rec["daily_check"] if f["_date"] and start <= f["_date"] <= last}

    def pct(a, b):
        return round(100.0 * a / b, 1) if b else None
    return {"label": label, "start": start, "end": end,
            "harvests": len(harvests), "phi_ok": pct(sum(h["_ref"] not in phi_bad for h in harvests), len(harvests)),
            "decisions": len(decisions), "justified": pct(sum(d["_ref"] not in unjust for d in decisions), len(decisions)),
            "treatments": sorted(per_plot.items()), "water": sorted(water.items()),
            "days": days, "checked_days": len(checked), "daily_pct": pct(len(checked), days)}


def control_points(rec: dict[str, list[dict]]) -> list[dict]:
    """Изворите на контролните точки (табот P&Cs) и колку ќелии се скршени (#REF!)."""
    by_file: dict[str, dict] = {}
    for f in rec["pcs"]:
        s = by_file.setdefault(f["_file"], {"file": f["_file"], "rows": 0, "broken_rows": 0})
        s["rows"] += 1
        s["broken_rows"] += any("#REF!" in str(v) for k, v in f.items() if not k.startswith("_"))
    synced = {r["file_name"]: r["at"] for r in db.fetch_all(
        "SELECT file_name, max(last_synced_at) AS at FROM register_sources WHERE file_name = ANY(%s) GROUP BY file_name",
        (list(by_file),))} if by_file else {}
    for s in by_file.values():
        s["synced_at"] = synced.get(s["file"])
    return list(by_file.values())
