"""Извоз на интеграцискиот извештај во Excel и JSON (правило 16: извоз на сопствените податоци)."""
from __future__ import annotations

import io
import json

import xlsxwriter

from .. import db, timefmt
from . import analysis as A
from .engine import FINDING_CATEGORIES, MATCH_LABELS, SOURCE_LABELS
from .report import (
    SEVERITY_LABELS,
    SEVERITY_ORDER,
    STATUS_LABELS,
    folder_tree,
    load_run,
)

ROLE_FIELDS = (("code", "Код"), ("title", "Назив"), ("doc_type", "Тип"), ("standard", "Стандард"),
               ("version", "Верзија"), ("responsible", "Одговорно лице"), ("status", "Статус"))


def _dt(v):
    return timefmt.fmt_datetime(v) if v else ""


def to_xlsx(run_id: int) -> bytes:
    run = load_run(run_id)
    stats = run["stats"] or {}
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_urls": False})
    bold = wb.add_format({"bold": True})
    head = wb.add_format({"bold": True, "bg_color": "#E8F3E3", "border": 1, "text_wrap": True, "valign": "top"})
    wrap = wb.add_format({"text_wrap": True, "valign": "top"})
    link_fmt = wb.add_format({"font_color": "#1F6F3A", "underline": 1})
    title_fmt = wb.add_format({"bold": True, "font_size": 14})

    def table(ws, headers, rows, widths):
        for c, h in enumerate(headers):
            ws.write(0, c, h, head)
            ws.set_column(c, c, widths[c] if c < len(widths) else 18)
        for r, row in enumerate(rows, start=1):
            for c, v in enumerate(row):
                if isinstance(v, tuple) and len(v) == 2 and v[0]:
                    ws.write_url(r, c, v[0], link_fmt, string=v[1] or v[0])
                elif isinstance(v, tuple):
                    ws.write(r, c, v[1] or "")
                else:
                    ws.write(r, c, "" if v is None else v, wrap if isinstance(v, str) and len(v) > 40 else None)
        ws.freeze_panes(1, 0)
        if rows:
            ws.autofilter(0, 0, len(rows), len(headers) - 1)

    # 1. Резиме
    ws = wb.add_worksheet("Резиме")
    ws.set_column(0, 0, 42)
    ws.set_column(1, 1, 70)
    ws.write(0, 0, f"ILIOS стандарди — интеграциски извештај #{run_id}", title_fmt)
    mappings = stats.get("mappings") or {"ifs": stats.get("mapping") or {}}
    summary = [
        ("Статус", STATUS_LABELS.get(run["status"], run["status"])),
        ("Коренски фолдер", f"{run['root_folder_name'] or ''} ({run['root_folder_id']})"),
        ("Започнато", _dt(run["started_at"])),
        ("Завршено", _dt(run["finished_at"])),
        ("Пуштил", run.get("started_by_name") or ""),
        ("Потврдено", f"{_dt(run['approved_at'])} — {run.get('approved_by_name') or ''}" if run["approved_at"] else "Не"),
        ("Белешка при потврда", run.get("approval_note") or ""),
        ("Фолдери", stats.get("folders", 0)),
        ("Датотеки", stats.get("files", 0)),
        ("Кратенки", stats.get("shortcuts", 0)),
        *[row for src, m in mappings.items() for row in (
            (f"Master Mapping ({SOURCE_LABELS.get(src, src)})", f"{m.get('name', '—')} ({m.get('format', '')})"),
            (f"Редови во Master Mapping ({SOURCE_LABELS.get(src, src)})", m.get("rows", 0)))],
        ("Профилирани табели", stats.get("profiled_tables", 0)),
        ("Грешки при читање", stats.get("read_errors", 0)),
        ("Service account", stats.get("service_account") or ""),
        ("Повици кон Google API", stats.get("api_requests") or ""),
    ]
    for i, (k, v) in enumerate(summary, start=2):
        ws.write(i, 0, k, bold)
        ws.write(i, 1, v)
    r = len(summary) + 3
    ws.write(r, 0, "Видови датотеки", bold)
    for k, n in sorted((stats.get("by_kind") or {}).items(), key=lambda kv: -kv[1]):
        r += 1
        ws.write(r, 0, A.KIND_LABELS.get(k, k))
        ws.write(r, 1, n)
    r += 2
    for src, m in mappings.items():
        ws.write(r, 0, f"Поврзување на Master Mapping ({SOURCE_LABELS.get(src, src)})", bold)
        for k, n in (m.get("match") or {}).items():
            r += 1
            ws.write(r, 0, MATCH_LABELS.get(k, k))
            ws.write(r, 1, n)
        r += 2
    ws.write(r, 0, "Сите податоци се прочитани во режим само за читање; ништо во Google Drive не е изменето.")

    # 2. Структура
    ws = wb.add_worksheet("Структура")
    tree = folder_tree(run_id, max_depth=None)
    table(ws, ["Патека", "Длабочина", "Подфолдери", "Датотеки (директно)", "Датотеки (вкупно)", "Линк", "Грешка"],
          [(t["path"], t["depth"], t["subfolders"], t["direct_files"], t["total_files"],
            (t["web_view_link"], "Отвори"), t["error"] or "") for t in tree],
          [70, 10, 12, 18, 16, 10, 40])

    # 3. Датотеки
    ws = wb.add_worksheet("Датотеки")
    items = db.fetch_all(
        "SELECT * FROM discovery_items WHERE run_id = %s AND kind <> 'folder' ORDER BY path", (run_id,))
    table(ws, ["Патека", "Име", "Вид", "Категорија (предлог)", "Код (предлог)", "Изменето", "Изменил",
               "Сопственик", "Големина (B)", "Drive File ID", "Линк", "Грешка"],
          [(i["path"], i["name"], A.KIND_LABELS.get(i["kind"], i["kind"]),
            A.CATEGORY_LABELS.get(i["category"] or "", i["category"] or ""), i["extracted_code"] or "",
            _dt(i["modified_at"]), i["last_modified_by"] or "", i["owner_email"] or "", i["size_bytes"],
            i["drive_file_id"], (i["web_view_link"], "Отвори"), i["error"] or "") for i in items],
          [60, 40, 12, 24, 14, 16, 20, 26, 12, 36, 10, 36])

    # 4. Master Mapping
    ws = wb.add_worksheet("Master Mapping")
    rows = db.fetch_all(
        """
        SELECT m.*, i.name AS file_name, i.web_view_link AS file_link, i.path AS file_path
          FROM discovery_mapping_rows m
          LEFT JOIN discovery_items i ON i.run_id = m.run_id AND i.drive_file_id = m.matched_drive_file_id
         WHERE m.run_id = %s ORDER BY m.source, m.sheet_title, m.row_number
        """, (run_id,))
    table(ws, ["Извор", "Таб", "Ред", *[label for _f, label in ROLE_FIELDS], "Поврзување", "Датотека", "Патека",
               "Линк", "Белешка"],
          [(SOURCE_LABELS.get(m["source"], m["source"]), m["sheet_title"], m["row_number"],
            *[m[f] or "" for f, _l in ROLE_FIELDS],
            MATCH_LABELS.get(m["match_status"], m["match_status"]), m["file_name"] or "", m["file_path"] or "",
            (m["file_link"], "Отвори"), m["note"] or "") for m in rows],
          [14, 18, 6, 14, 40, 16, 14, 10, 20, 14, 24, 40, 50, 10, 50])

    # 5. Наоди
    ws = wb.add_worksheet("Наоди")
    findings = db.fetch_all(f"SELECT * FROM discovery_findings WHERE run_id = %s ORDER BY {SEVERITY_ORDER}, id",
                            (run_id,))
    table(ws, ["#", "Делница", "Важност", "Наод", "Детали", "Број датотеки", "Број редови"],
          [(f["id"], FINDING_CATEGORIES.get(f["category"], f["category"]),
            SEVERITY_LABELS.get(f["severity"], f["severity"]), f["title"], f["detail"] or "",
            len(f["drive_file_ids"]), len(f["mapping_row_ids"])) for f in findings],
          [8, 30, 12, 60, 70, 14, 12])

    # 6. Наоди — детали
    ws = wb.add_worksheet("Наоди - детали")
    by_id = {i["drive_file_id"]: i for i in items}
    folders = {i["drive_file_id"]: i for i in db.fetch_all(
        "SELECT drive_file_id, name, path, web_view_link, kind FROM discovery_items WHERE run_id = %s AND kind = 'folder'",
        (run_id,))}
    rows_by_id = {m["id"]: m for m in rows}
    detail_rows = []
    for f in findings:
        for fid in f["drive_file_ids"]:
            it = by_id.get(fid) or folders.get(fid)
            detail_rows.append((f["id"], f["title"], "Датотека", it["path"] if it else fid, it["name"] if it else "",
                                (it["web_view_link"] if it else None, "Отвори")))
        for rid in f["mapping_row_ids"]:
            m = rows_by_id.get(rid)
            if m:
                detail_rows.append((f["id"], f["title"], "Ред во Master Mapping",
                                    f"{m['sheet_title']} / ред {m['row_number']}",
                                    " — ".join(x for x in (m["code"], m["title"]) if x), (None, "")))
    table(ws, ["Наод #", "Наод", "Вид", "Патека / ред", "Име / код и назив", "Линк"], detail_rows,
          [8, 50, 20, 60, 50, 10])

    # 7. Регистри и формулари
    ws = wb.add_worksheet("Регистри")
    reg_rows = []
    for i in items:
        prof = i["profile"]
        if not prof:
            continue
        for t in prof.get("tabs", []):
            reg_rows.append((i["path"], t.get("title", ""), t.get("header_row") or "", ", ".join(t.get("headers", [])),
                             ", ".join(t.get("date_columns", [])),
                             "–".join(str(y) for y in t.get("years_in_sample", [])), t.get("data_rows", ""),
                             (i["web_view_link"], "Отвори")))
    table(ws, ["Датотека", "Таб", "Ред со заглавија", "Колони", "Колони со датум", "Години (примерок)",
               "Редови (прибл.)", "Линк"], reg_rows, [60, 20, 10, 80, 24, 14, 12, 10])

    wb.close()
    return buf.getvalue()


def to_json(run_id: int) -> bytes:
    run = load_run(run_id)
    payload = {
        "run": db.to_jsonable(run),
        "findings": db.to_jsonable(db.fetch_all(
            f"SELECT * FROM discovery_findings WHERE run_id = %s ORDER BY {SEVERITY_ORDER}, id", (run_id,))),
        "mapping_rows": db.to_jsonable(db.fetch_all(
            "SELECT * FROM discovery_mapping_rows WHERE run_id = %s ORDER BY source, sheet_title, row_number", (run_id,))),
        "items": db.to_jsonable(db.fetch_all(
            "SELECT * FROM discovery_items WHERE run_id = %s ORDER BY path", (run_id,))),
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
