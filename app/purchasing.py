"""ФАЗА 5А: набавки (I1), прием (I2) и добавувачи (I3) — само читање од регистрите на Фаза 3.

Внесувањето останува во Drive (одговор 1: „подоцна“ за 5Б). Апликацијата ги поврзува записите,
дава потсетници и извештај за неусогласености, без да менува ништо.
"""
from __future__ import annotations

import datetime as dt
import re

from . import audit, db, security, settings_store, timefmt
from .doccontrol import DocError
from .registers import parse_date

# Одговори на ревизорот за Фаза 5 (02.12.2026): 6 → 60 дена, 14 → 7 дена.
CERT_WARN_DAYS = 60
NO_RECEIPT_DAYS = 7
KINDS = {"purchases": "Набавки (I1)", "receipts": "Прием на роба (I2)", "suppliers": "Оценки на добавувачи (I3)",
         "profiles": "Профил на добавувачи (I3, без датум)"}

# Насловите на колоните се од вистинските регистри на ILIOS (Discovery #3); се споредуваат нормализирано.
COL = {
    "supplier": ("добавувач", "доставувач", "име на компанија", "име на фирмата"),
    "date": ("датум",),
    "receipt_date": ("датум на прием",),
    "decision": ("одлука за прием",),
    "status": ("статус",),
    "expiry": ("рок на важност",),
    "certs": ("сертификати",),
    "next_eval": ("следна оценка",),
    "score": ("вкупно", "нова оценка"),
}


def norm(text) -> str:
    """Име за споредба: мали букви, без наводници и интерпункција, едно празно место."""
    t = re.sub(r"[\"'„“”‘’«».,;:()\-–]", " ", str(text or "").lower())
    return " ".join(t.split())


def _cell(cells, key: str) -> str:
    wanted = COL[key]
    for h, v in cells:
        if norm(h) in wanted and str(v or "").strip():
            return str(v).strip()
    return ""


def register_for(kind: str) -> dict | None:
    rid = settings_store.get(f"purchasing.{kind}_register")
    if not rid:
        return None
    reg = db.fetch_one("SELECT * FROM registers WHERE id = %s", (rid,))
    if reg and reg["restricted"] and not security.can("registers_restricted", "read"):
        return None
    return reg


def choose_registers(form, user) -> None:
    changes = {}
    for kind, label in KINDS.items():
        raw = (form.get(kind) or "").strip()
        if raw and not db.fetch_val("SELECT 1 FROM registers WHERE id = %s", (int(raw) if raw.isdigit() else 0,)):
            raise DocError(f"Непостоечки регистар за „{label}“.")
        changes[f"purchasing.{kind}_register"] = int(raw) if raw else None
    settings_store.save(changes, user)


def _records(reg: dict | None) -> list[dict]:
    if not reg:
        return []
    return db.fetch_all("SELECT sheet_title, row_number, entry_no, cells FROM register_records WHERE register_id = %s "
                        "AND voided_at IS NULL ORDER BY sheet_title, row_number, entry_no", (reg["id"],))


def aliases() -> dict[str, str]:
    return {r["alias_key"]: r["supplier"] for r in db.fetch_all("SELECT alias_key, supplier FROM supplier_aliases")}


def add_alias(alias: str | None, supplier: str | None, user) -> None:
    alias, supplier = (alias or "").strip(), (supplier or "").strip()
    if not alias or not supplier:
        raise DocError("Внесете го името како што е напишано во I1/I2 и добавувачот од I3.")
    if db.fetch_val("SELECT 1 FROM supplier_aliases WHERE alias_key = %s", (norm(alias),)):
        raise DocError(f"За „{alias}“ веќе постои алијас.")
    with db.tx():
        aid = db.fetch_val("INSERT INTO supplier_aliases (alias, alias_key, supplier, created_by) "
                           "VALUES (%s, %s, %s, %s) RETURNING id", (alias, norm(alias), supplier, user["id"]))
        audit.log("supplier_alias.added", entity_type="supplier_alias", entity_id=aid,
                  summary=f"„{alias}“ = „{supplier}“", after={"alias": alias, "supplier": supplier})


def remove_alias(alias_id: int, user) -> None:
    with db.tx():
        row = db.fetch_one("DELETE FROM supplier_aliases WHERE id = %s RETURNING alias, supplier", (alias_id,))
        if not row:
            raise DocError("Алијасот не постои.")
        audit.log("supplier_alias.removed", entity_type="supplier_alias", entity_id=alias_id,
                  summary=f"„{row['alias']}“ = „{row['supplier']}“", before=dict(row))


def _col_letter(i: int) -> str:
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def refresh_statuses(client, user) -> dict:
    """„Одобрен“ = статус од паѓачкото мени во колоната „Статус“ на I3 (ревизорот, Ф5, 02.12.2026).
    Само читање: опциите се читаат од валидацијата на податоци во Google Sheet."""
    files: dict[str, tuple[str, set]] = {}
    for k in ("suppliers", "profiles"):
        if reg := register_for(k):
            for r in db.fetch_all("SELECT drive_file_id, file_name, sheet_title FROM register_sources WHERE register_id = %s",
                                  (reg["id"],)):
                files.setdefault(r["drive_file_id"], (r["file_name"], set()))[1].add(r["sheet_title"])
    if not files:
        raise DocError("Прво изберете го регистарот I3 (оценки или профил на добавувачи) погоре.")
    values, seen = [], []
    for file_id, (name, src_tabs) in files.items():
        # Само табовите што се извори на I3 („*“ = сите табови со иста структура).
        titles = [t["title"] for t in client.spreadsheet_tabs(file_id)
                  if "*" in src_tabs or t["title"].strip() in {x.strip() for x in src_tabs}]
        for title, rows in client.sheet_grids(file_id, titles, max_rows=10).items():
            for hi, row in enumerate(rows):
                ci = next((i for i, c in enumerate(row) if norm(c.get("v")) in COL["status"]), None)
                if ci is None:
                    continue
                col = _col_letter(ci)
                rng = "'" + title.replace("'", "''") + f"'!{col}{hi + 2}:{col}{hi + 500}"
                lists = client.validation_lists(file_id, rng)
                seen.append({"file": name, "tab": title, "column": col, "lists": len(lists)})
                values += [v for lst in lists for v in lst]
                break
    if not seen:
        raise DocError("Во I3 нема колона „Статус“.")
    result = {"values": sorted(dict.fromkeys(v.strip() for v in values if v.strip())), "sources": seen,
              "read_at": timefmt.local(dt.datetime.now(dt.UTC)).strftime("%d.%m.%Y %H:%M")}
    settings_store.save({"purchasing.approved_statuses": result}, user)
    return result


def approved_statuses() -> dict | None:
    return settings_store.get("purchasing.approved_statuses")


def suppliers() -> dict[str, dict]:
    """Добавувачите од I3: профил (статус, сертификати, рок) и оценки (следна оценка)."""
    today = timefmt.today()
    a = approved_statuses()
    # „Одбиен“ е во менито на I3, но одбиен добавувач не е одобрен: исклучен и прикажан на страницата (прашање за ревизорот).
    allowed = {norm(v) for v in a["values"] if not norm(v).startswith("одбиен")} if a else None
    out: dict[str, dict] = {}
    # Оценките и профилот се посебни регистри: профилот нема колона за датум.
    for r in _records(register_for("suppliers")) + _records(register_for("profiles")):
        name = _cell(r["cells"], "supplier")
        if not name:
            continue
        s = out.setdefault(norm(name), {"name": name, "status": "", "certs": "", "expiry": None, "expiry_raw": "",
                                        "next_eval": None, "evals": []})
        if _cell(r["cells"], "next_eval") or _cell(r["cells"], "score"):
            s["evals"].append({"date": parse_date(_cell(r["cells"], "date")), "tab": r["sheet_title"],
                               "score": _cell(r["cells"], "score"), "status": _cell(r["cells"], "status"),
                               "next": parse_date(_cell(r["cells"], "next_eval"))})
        else:  # профил (Supplier_Profile / Општа листа)
            s["status"] = _cell(r["cells"], "status") or s["status"]
            s["certs"] = _cell(r["cells"], "certs") or s["certs"]
            s["expiry_raw"] = _cell(r["cells"], "expiry") or s["expiry_raw"]
            s["expiry"] = parse_date(s["expiry_raw"]) or s["expiry"]
    for s in out.values():
        s["evals"].sort(key=lambda e: e["date"] or dt.date.min)
        last = s["evals"][-1] if s["evals"] else None
        s["next_eval"] = last["next"] if last else None
        s["status"] = s["status"] or (last["status"] if last else "")
        s["cert_expired"] = bool(s["expiry"] and s["expiry"] < today)
        s["cert_soon"] = bool(s["expiry"] and today <= s["expiry"] <= today + dt.timedelta(days=CERT_WARN_DAYS))
        s["eval_overdue"] = bool(s["next_eval"] and s["next_eval"] < today)
        # None = непознато (паѓачкото мени уште не е прочитано); празен статус = не е одобрен.
        s["approved"] = None if allowed is None else norm(s["status"]) in allowed
    return dict(sorted(out.items(), key=lambda kv: kv[1]["name"].lower()))


def _resolve(name: str, known: dict, alias_map: dict) -> str | None:
    key = norm(name)
    if key in known:
        return key
    target = alias_map.get(key)
    return norm(target) if target and norm(target) in known else None


def report() -> dict:
    """Извештај за неусогласености I1 ↔ I2 ↔ I3 (дел 3.2 од предлогот). Ништо не се менува."""
    today = timefmt.today()
    regs = {k: register_for(k) for k in KINDS}
    known, alias_map = suppliers(), aliases()
    unknown: dict[str, dict] = {}
    by_status: dict[str, int] = {}
    not_accepted, no_receipt = [], []
    for kind in ("purchases", "receipts"):
        for r in _records(regs[kind]):
            name = _cell(r["cells"], "supplier")
            hit = _resolve(name, known, alias_map) if name else None
            if name and known and not hit:
                u = unknown.setdefault(norm(name), {"name": name, "purchases": 0, "receipts": 0})
                u[kind] += 1
            if kind == "receipts":
                status = known[hit]["status"] if hit else ("нема во I3" if name else "без добавувач")
                by_status[status or "без статус"] = by_status.get(status or "без статус", 0) + 1
                decision = _cell(r["cells"], "decision")
                if decision and not norm(decision).startswith("прифат"):
                    not_accepted.append({**r, "supplier": name, "decision": decision,
                                         "date": _cell(r["cells"], "receipt_date")})
            else:
                bought = parse_date(_cell(r["cells"], "date"))
                if bought and bought <= today - dt.timedelta(days=NO_RECEIPT_DAYS) \
                        and not _cell(r["cells"], "receipt_date"):
                    no_receipt.append({**r, "supplier": name, "date": bought})
    return {"regs": regs, "unknown": sorted(unknown.values(), key=lambda u: -(u["purchases"] + u["receipts"])),
            "by_status": sorted(by_status.items(), key=lambda kv: -kv[1]), "not_accepted": not_accepted,
            "no_receipt": sorted(no_receipt, key=lambda r: r["date"]), "known": len(known)}


# ------------------------------------------------------------------ картички на формулари (точка 16)
CARD_FIELDS = {
    "filled_by": "Кој го пополнува",
    "approved_by": "Кој го одобрува",
    "required_fields": "Задолжителни полиња",
    "evidence": "Потребни докази",
    "kpis": "KPI што може да се генерираат",
}


def _doc_id(ref: str | None) -> int | None:
    ref = (ref or "").strip()
    if not ref:
        return None
    did = db.fetch_val("SELECT id FROM documents WHERE public_id = %s OR upper(original_code) = upper(%s) "
                       "ORDER BY status = 'active' DESC, id LIMIT 1", (ref, ref))
    if not did:
        raise DocError(f"Документот „{ref}“ не е пронајден (внесете Document ID или код).")
    return did


def save_card(form, user, can_restricted: bool) -> int:
    doc_id = _doc_id(form.get("document"))
    if not doc_id:
        raise DocError("Изберете го формуларот (Document ID или код).")
    reg = (form.get("register_id") or "").strip()
    values = {k: (form.get(k) or "").strip() or None for k in CARD_FIELDS}
    values["register_id"] = int(reg) if reg.isdigit() else None
    if values["register_id"]:
        restricted = db.fetch_val("SELECT restricted FROM registers WHERE id = %s", (values["register_id"],))
        if restricted is None or (restricted and not can_restricted):
            raise DocError("Регистарот не постои.")
    values["governing_document_id"] = _doc_id(form.get("governing_document"))
    before = db.fetch_one("SELECT * FROM form_cards WHERE document_id = %s", (doc_id,))
    cols = list(values)
    with db.tx():
        cid = db.fetch_val(
            f"""INSERT INTO form_cards (document_id, {', '.join(cols)}, updated_by)
                VALUES (%s, {', '.join(['%s'] * len(cols))}, %s)
                ON CONFLICT (document_id) DO UPDATE SET {', '.join(f'{c} = EXCLUDED.{c}' for c in cols)},
                    updated_by = EXCLUDED.updated_by, updated_at = now() RETURNING id""",
            (doc_id, *values.values(), user["id"]))
        b, a = audit.diff({k: (before or {}).get(k) for k in cols}, values)
        audit.log("form_card.saved", entity_type="document", entity_id=doc_id,
                  summary="Картичка на формулар " + ("изменета" if before else "внесена"), before=b, after=a)
    return cid


def cards() -> list[dict]:
    return db.fetch_all(
        """SELECT c.*, d.public_id, d.original_code, d.title, r.name AS register_name, r.restricted AS register_restricted,
                  g.public_id AS gov_public_id, g.original_code AS gov_code
             FROM form_cards c JOIN documents d ON d.id = c.document_id
             LEFT JOIN registers r ON r.id = c.register_id LEFT JOIN documents g ON g.id = c.governing_document_id
            ORDER BY d.original_code NULLS LAST, d.public_id""")
