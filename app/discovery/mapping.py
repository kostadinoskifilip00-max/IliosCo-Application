"""Читање на Master Mapping (Google Sheet или Excel) и поврзување на редовите
со документите во Drive. Master Mapping само се чита — никогаш не се менува."""
from __future__ import annotations

import datetime as dt
import io
import re
from collections import defaultdict

from openpyxl import load_workbook

from . import analysis as A

MAPPING_NAME_HINTS = ("master mapping", "master map", "мастер мапинг", "мастер мапирање", "мастер мапа",
                      "mapping на документи", "мапирање на документи")

INACTIVE_STATUS_WORDS = ("повлечен", "повлечена", "неважечк", "архив", "заменет", "заменета", "стар",
                         "неактив", "withdrawn", "obsolete", "inactive", "superseded", "archived")


def is_mapping_candidate(name: str, kind: str) -> bool:
    if kind not in ("gsheet", "excel"):
        return False
    n = A.normalize_name(name)
    return any(h in n for h in MAPPING_NAME_HINTS)


# ------------------------------------------------------------------ Excel
def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "ДА" if value else "НЕ"
    if isinstance(value, dt.datetime):
        if value.hour or value.minute or value.second:
            return value.strftime("%d.%m.%Y %H:%M")
        return value.strftime("%d.%m.%Y")
    if isinstance(value, dt.date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


_HYPERLINK_FORMULA = re.compile(r'^=\s*HYPERLINK\(\s*"([^"]+)"', re.IGNORECASE)


def xlsx_to_tabs(data: bytes, max_rows: int = 5000, with_links: bool = True, max_tabs: int = 30) -> list[dict]:
    """Excel → [{"title", "hidden", "rows": [[{"v", "links"}]]}]."""
    values_wb = load_workbook(io.BytesIO(data), read_only=not with_links, data_only=True)
    formulas_wb = load_workbook(io.BytesIO(data), read_only=False, data_only=False) if with_links else None
    tabs = []
    for ws in values_wb.worksheets[:max_tabs]:
        fws = formulas_wb[ws.title] if formulas_wb is not None else None
        rows = []
        for r_idx, row in enumerate(ws.iter_rows(max_row=max_rows), start=1):
            cells = []
            for c_idx, cell in enumerate(row, start=1):
                links = []
                if with_links:
                    hl = getattr(cell, "hyperlink", None)
                    if hl is not None and getattr(hl, "target", None):
                        links.append(hl.target)
                    if fws is not None:
                        fv = fws.cell(row=r_idx, column=c_idx).value
                        if isinstance(fv, str):
                            m = _HYPERLINK_FORMULA.match(fv)
                            if m:
                                links.append(m.group(1))
                cells.append({"v": _cell_text(cell.value), "links": links})
            rows.append(cells)
        tabs.append({"title": ws.title, "hidden": ws.sheet_state != "visible", "rows": rows})
    return tabs


def xlsx_profiles(data: bytes, head_rows: int = 40, max_tabs: int = 10) -> list[dict]:
    """Брз профил на Excel регистар (без линкови): заглавија и број на редови."""
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets[:max_tabs]:
        head = []
        for row in ws.iter_rows(max_row=head_rows, values_only=True):
            head.append([_cell_text(v) for v in row])
        total = ws.max_row if isinstance(ws.max_row, int) else None
        prof = A.profile_table(head, total)
        prof["title"] = ws.title
        out.append(prof)
    wb.close()
    return out


# ------------------------------------------------------------------ парсирање
def _resolve_configured_roles(headers: list[str], columns_cfg: dict) -> dict[str, dict]:
    roles = {}
    norm_headers = [A.normalize_text(h) for h in headers]
    for role, ref in columns_cfg.items():
        ref_s = str(ref).strip()
        if not ref_s:
            continue
        idx = None
        if A.normalize_text(ref_s) in norm_headers:
            idx = norm_headers.index(A.normalize_text(ref_s))
        elif re.fullmatch(r"[A-Za-z]{1,3}", ref_s):
            idx = A.column_index(ref_s)
        if idx is not None and idx < len(headers):
            roles[role] = {"index": idx, "header": headers[idx], "confidence": "потврдено"}
    return roles


def parse_mapping(tabs: list[dict], cfg: dict) -> dict:
    sheet_title = (cfg.get("sheet_title") or "").strip()
    header_row_cfg = cfg.get("header_row")
    columns_cfg = {k: v for k, v in (cfg.get("columns") or {}).items() if v}
    out_tabs, out_rows = [], []
    for tab in tabs:
        title = tab["title"]
        # Табовите во Sheets често завршуваат со празно место, а поставката се зачувува без него.
        if sheet_title and title.strip() != sheet_title:
            out_tabs.append({"title": title, "status": "skipped", "note": "Не е табот избран во Поставки."})
            continue
        texts = [[c["v"] for c in row] for row in tab["rows"]]
        if header_row_cfg:
            h = int(header_row_cfg) - 1
            if h < 0 or h >= len(texts):
                h = None
        else:
            h = A.detect_header_row(texts)
        if h is None:
            out_tabs.append({"title": title, "status": "no_header", "rows": len(texts),
                             "note": "Не е препознаен ред со заглавија."})
            continue
        headers = A.unique_headers([str(v) for v in texts[h]])
        if columns_cfg:
            roles, source = _resolve_configured_roles(headers, columns_cfg), "config"
        else:
            roles, source = A.suggest_column_roles(headers), "suggested"
        if not sheet_title and not ({"code", "title", "link"} & roles.keys()):
            out_tabs.append({"title": title, "status": "no_roles", "header_row": h + 1, "headers": headers,
                             "note": "Нема колона за код, назив или линк — табот не е третиран како мапа."})
            continue
        n = 0
        for r in range(h + 1, len(tab["rows"])):
            row = tab["rows"][r]
            if not any((c["v"] or "").strip() or c["links"] for c in row):
                continue

            def val(role, _row=row, _roles=roles):
                info = _roles.get(role)
                if not info or info["index"] >= len(_row):
                    return None
                return (_row[info["index"]]["v"] or "").strip() or None

            links: list[str] = []
            for c in row:
                links.extend(c["links"])
                links.extend(A.urls_in(c["v"]))
            links = list(dict.fromkeys(links))
            link_ids: list[str] = []
            for link in links:
                for i in A.extract_drive_ids(link):
                    if i not in link_ids:
                        link_ids.append(i)
            bare = val("link")
            if bare and not A.urls_in(bare):
                pid = A.parse_drive_id(bare)
                if pid and pid not in link_ids:
                    link_ids.append(pid)
            out_rows.append({
                "sheet_title": title,
                "row_number": r + 1,
                "cells": {headers[j]: (row[j]["v"] if j < len(row) else "") for j in range(len(headers))},
                "links": links,
                "link_ids": link_ids,
                "code": val("code"),
                "title": val("title"),
                "doc_type": val("doc_type"),
                "standard": val("standard"),
                "version": val("version"),
                "responsible": val("responsible"),
                "status": val("status"),
            })
            n += 1
        out_tabs.append({
            "title": title,
            "status": "parsed",
            "hidden": tab.get("hidden", False),
            "header_row": h + 1,
            "headers": headers,
            "roles": {role: info["header"] for role, info in roles.items()},
            "roles_confidence": {role: info["confidence"] for role, info in roles.items()},
            "roles_source": source,
            "data_rows": n,
        })
    return {"tabs": out_tabs, "rows": out_rows}


# ------------------------------------------------------------------ поврзување
def match_rows(rows: list[dict], files: list[dict]) -> None:
    """Го пополнува match_status за секој ред. Статусот „unknown_link“ значи
    линк кон датотека што не е под коренот — engine потоа проверува дали постои."""
    by_id = {f["drive_file_id"]: f for f in files}
    compact_names = [(A.compact_code(A.strip_extension(f["name"])), f) for f in files if f["kind"] != "folder"]
    by_name: dict[str, list[dict]] = defaultdict(list)
    by_name_wo_code: dict[str, list[dict]] = defaultdict(list)
    for f in files:
        if f["kind"] == "folder":
            continue
        by_name[A.normalize_name(f["name"])].append(f)
        if f.get("extracted_code"):
            rx = A.code_regex(f["extracted_code"])
            if rx:
                rest = A.normalize_text(rx.sub(" ", A.strip_extension(f["name"]), count=1))
                if rest:
                    by_name_wo_code[rest].append(f)

    for row in rows:
        row["match_status"], row["matched_drive_file_id"], row["candidates"], row["note"] = None, None, [], None
        notes = []
        docs = [i for i in row["link_ids"] if i in by_id and by_id[i]["kind"] != "folder"]
        folders = [i for i in row["link_ids"] if i in by_id and by_id[i]["kind"] == "folder"]
        unknown = [i for i in row["link_ids"] if i not in by_id]
        if docs:
            row["match_status"], row["matched_drive_file_id"] = "link", docs[0]
            if len(docs) > 1:
                notes.append(f"Редот има {len(docs)} линкови кон документи; земен е првиот.")
                row["candidates"] = docs
            row["note"] = " ".join(notes) or None
            continue
        if folders:
            notes.append("Линкот води кон фолдер, не кон документ.")
        matched = None
        if row.get("code"):
            cc = A.compact_code(row["code"])
            rx = A.code_regex(row["code"])
            cands = []
            if rx and cc:
                cands = [f for c, f in compact_names if cc in c and rx.search(A.strip_extension(f["name"]))]
            if len(cands) == 1:
                matched, row["match_status"] = cands[0], "code"
            elif len(cands) > 1:
                t = A.normalize_text(row.get("title"))
                narrowed = [f for f in cands if t and t in A.normalize_name(f["name"])]
                active = [f for f in (narrowed or cands) if not A.looks_archived(f["path"])]
                if len(narrowed) == 1:
                    matched, row["match_status"] = narrowed[0], "code"
                    notes.append(f"Кодот се појавува во {len(cands)} датотеки; избрана е онаа со истиот назив.")
                elif len(active) == 1:
                    matched, row["match_status"] = active[0], "code"
                    notes.append(f"Кодот се појавува во {len(cands)} датотеки; изоставени се оние во архивски "
                                 "фолдери или со „стара“ во името.")
                else:
                    row["match_status"] = "ambiguous"
                    row["candidates"] = [f["drive_file_id"] for f in cands][:20]
                    notes.append(f"Кодот се појавува во {len(cands)} датотеки.")
        if matched is None and row["match_status"] != "ambiguous" and row.get("title"):
            t = A.normalize_text(row["title"])
            cands = by_name.get(t) or by_name_wo_code.get(t) or []
            if len(cands) == 1:
                matched, row["match_status"] = cands[0], "title"
            elif len(cands) > 1:
                row["match_status"] = "ambiguous"
                row["candidates"] = [f["drive_file_id"] for f in cands][:20]
                notes.append(f"Називот одговара на {len(cands)} датотеки.")
        if matched is not None:
            row["matched_drive_file_id"] = matched["drive_file_id"]
        elif row["match_status"] != "ambiguous":
            if unknown:
                row["match_status"] = "unknown_link"
                row["candidates"] = unknown[:5]
            elif not (row.get("code") or row.get("title")):
                row["match_status"] = "no_key"
                notes.append("Редот нема код, назив ни линк.")
            else:
                row["match_status"] = "not_found"
        row["note"] = " ".join(notes) or None


def is_inactive_status(value: str | None) -> bool:
    v = A.normalize_text(value)
    return bool(v) and any(w in v for w in INACTIVE_STATUS_WORDS)
