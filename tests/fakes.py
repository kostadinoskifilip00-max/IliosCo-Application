"""Симулиран Google Drive / Sheets за тестови (без мрежа)."""
from __future__ import annotations

import hashlib
import io

from openpyxl import Workbook

from app.google.client import FOLDER_MIME, GoogleApiError

GDOC = "application/vnd.google-apps.document"
GSHEET = "application/vnd.google-apps.spreadsheet"
GFORM = "application/vnd.google-apps.form"
SHORTCUT = "application/vnd.google-apps.shortcut"
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def fid(name: str) -> str:
    """Реалистичен Drive ID (33 знаци) изведен од името."""
    return "1" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:32]


class FakeGoogle:
    service_account_email = "ilios-discovery@ilios-test.iam.gserviceaccount.com"

    def __init__(self):
        self.files: dict[str, dict] = {}
        self.children: dict[str, list[str]] = {}
        self.sheets: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self.errors: dict[str, GoogleApiError] = {}
        self.outside: dict[str, dict] = {}
        self.request_count = 0

    # ------------------------------------------------------------ градење
    def add(self, name: str, mime: str, parent: str | None, **extra) -> str:
        file_id = extra.pop("id", None) or fid((parent or "") + "/" + name)
        meta = {
            "id": file_id, "name": name, "mimeType": mime, "parents": [parent] if parent else [],
            "modifiedTime": extra.pop("modified", "2026-11-20T09:30:00.000Z"),
            "createdTime": "2024-03-01T08:00:00.000Z",
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
            "owners": [{"displayName": "Квалитет ILIOS", "emailAddress": "kvalitet@ilios.mk"}],
            "lastModifyingUser": {"displayName": "Квалитет ILIOS"},
            "version": "12",
        }
        if mime == FOLDER_MIME:
            meta["webViewLink"] = f"https://drive.google.com/drive/folders/{file_id}"
        meta.update(extra)
        self.files[file_id] = meta
        if parent:
            self.children.setdefault(parent, []).append(file_id)
        return file_id

    # ------------------------------------------------------------ API
    def _check(self, file_id):
        self.request_count += 1
        if file_id in self.errors:
            raise self.errors[file_id]

    def get_file(self, file_id, fields=None):
        self._check(file_id)
        if file_id in self.files:
            meta = dict(self.files[file_id])
            meta.setdefault("capabilities", {"canEdit": False, "canShare": False})
            return meta
        if file_id in self.outside:
            return dict(self.outside[file_id])
        raise GoogleApiError(404, "File not found", "notFound")

    def iter_children(self, folder_id, drive_id=None):
        self._check(folder_id)
        for cid in self.children.get(folder_id, []):
            yield dict(self.files[cid])

    def download(self, file_id, max_bytes):
        self._check(file_id)
        data = self.blobs.get(file_id)
        if data is None:
            raise GoogleApiError(404, "No content", "notFound")
        if len(data) > max_bytes:
            raise GoogleApiError(413, "too large", "tooLarge")
        return data

    def export(self, file_id, mime_type, max_bytes):
        self._check(file_id)
        meta = self.files.get(file_id)
        if meta is None or not meta["mimeType"].startswith("application/vnd.google-apps."):
            raise GoogleApiError(403, "Export only supports Docs Editors files.", "fileNotExportable")
        data = self.blobs.get(f"{file_id}:{mime_type}") or f"%PDF-1.4 извоз {meta['name']}".encode()
        if len(data) > max_bytes:
            raise GoogleApiError(403, "This file is too large to be exported.", "exportSizeLimitExceeded")
        return data

    def spreadsheet_tabs(self, spreadsheet_id):
        self._check(spreadsheet_id)
        sheet = self.sheets[spreadsheet_id]
        return [{"title": t["title"], "hidden": t.get("hidden", False), "sheetId": i, "index": i}
                for i, t in enumerate(sheet["tabs"])]

    def sheet_grids(self, spreadsheet_id, titles, max_rows=5000, max_col="AZ"):
        self._check(spreadsheet_id)
        sheet = self.sheets[spreadsheet_id]
        out = {}
        for t in sheet["tabs"]:
            if t["title"] in titles:
                out[t["title"]] = [[c if isinstance(c, dict) else {"v": c, "links": []} for c in row]
                                   for row in t["rows"]][:max_rows]
        return out

    def sheet_profiles_raw(self, spreadsheet_id, titles, head_rows=40):
        self._check(spreadsheet_id)
        sheet = self.sheets[spreadsheet_id]
        out = {}
        for t in sheet["tabs"]:
            if t["title"] in titles:
                rows = [[c["v"] if isinstance(c, dict) else c for c in row] for row in t["rows"]]
                out[t["title"]] = (rows[:head_rows], len(rows))
        return out


def xlsx_bytes(rows: list[list], title: str = "Лист1", links: dict | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    for (row, col), url in (links or {}).items():
        ws.cell(row=row, column=col).hyperlink = url
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_ilios_drive() -> tuple[FakeGoogle, dict]:
    """Реалистична структура на документација на ILIOS за тестовите."""
    g = FakeGoogle()
    ids: dict[str, str] = {}
    root = g.add("ILIOS Документација", FOLDER_MIME, None, id="1RootFolderIliosDokumentacija00001")
    ids["root"] = root
    mm_folder = g.add("00 Master Mapping", FOLDER_MIME, root)
    ifs = g.add("01 IFS Food v8", FOLDER_MIME, root)
    proc = g.add("Процедури", FOLDER_MIME, ifs)
    forms = g.add("Формулари", FOLDER_MIME, ifs)
    arch = g.add("Архива", FOLDER_MIME, ifs)
    gg = g.add("02 GlobalG.A.P.", FOLDER_MIME, root)
    rec = g.add("Записници", FOLDER_MIME, root)

    ids["pr01"] = g.add("PR-01 Контрола на документи.docx", DOCX, proc, md5Checksum="aaa111", size="48211")
    ids["pr02"] = g.add("PR-02 Прием на суровини.pdf", PDF, proc, md5Checksum="bbb222", size="120334")
    ids["pr03"] = g.add("ПР-03 Следливост.docx", DOCX, proc, md5Checksum="ccc333", size="30111")
    ids["pr04"] = g.add("PR-04 Хигиена v2.docx", DOCX, proc, md5Checksum="ddd444", size="30222")
    ids["f05"] = g.add("F-05 Чек-листа за хигиена.xlsx", XLSX, forms, md5Checksum="eee555", size="9000")
    ids["evid"] = g.add("Евиденција на прием 2025", GSHEET, forms)
    ids["form"] = g.add("Образец за обука", GFORM, forms)
    ids["pr02_old"] = g.add("PR-02 Прием на суровини стара верзија.pdf", PDF, arch, md5Checksum="fff666",
                            size="110000")
    ids["gg01"] = g.add("GG-PR-01 Заштита на растенија.pdf", PDF, gg, md5Checksum="ggg777", size="80000")
    ids["plan"] = g.add("План за ѓубрење 2026.xlsx", XLSX, gg, md5Checksum="hhh888", size="7000")
    ids["pr01_copy"] = g.add("PR-01 Контрола на документи (копија).docx", DOCX, gg, md5Checksum="aaa111",
                             size="48211")
    ids["treat"] = g.add("Регистар на третмани", GSHEET, gg)
    ids["zap"] = g.add("Записник интерна контрола 01.2026.pdf", PDF, rec, md5Checksum="iii999", size="5000")
    ids["shortcut"] = g.add("Кратенка кон стар фолдер", SHORTCUT, root,
                            shortcutDetails={"targetId": "1SomeOtherFolderOutsideRoot00000", "targetMimeType": FOLDER_MIME})
    ids["mixed"] = g.add("РR-09 мешано.docx", DOCX, root, md5Checksum="jjj000", size="1000")
    ids["mm"] = g.add("ILIOS Master Mapping", GSHEET, mm_folder)
    ids["outside"] = "1OutsideRootAlergeniProcedura0001"
    g.outside[ids["outside"]] = {"id": ids["outside"], "name": "PR-10 Управување со алергени",
                                 "mimeType": GDOC, "trashed": False}
    ids["missing"] = "1InaccessibleCalibrationFile00001"

    # Excel регистар со колона за датум
    g.blobs[ids["f05"]] = xlsx_bytes([
        ["Чек-листа за хигиена"],
        ["Датум", "Простор", "Состојба", "Потпис"],
        ["03.02.2025", "Магацин", "Во ред", "ИП"],
        ["10.01.2026", "Пакување", "Во ред", "ИП"],
    ], title="Чек-листа")
    # План: недостапен за преземање (симулирана грешка)
    g.errors[ids["plan"]] = GoogleApiError(403, "The user does not have sufficient permissions", "insufficientFilePermissions")
    g.sheets[ids["evid"]] = {"tabs": [{"title": "2025", "rows": [
        ["Датум на прием", "Добавувач", "Суровина", "Количина", "Резултат"],
        ["05.01.2025", "Агро А", "Јаболка", "1200", "Прифатено"],
        ["12.02.2025", "Агро Б", "Круши", "800", "Одбиено"],
    ]}]}
    g.sheets[ids["treat"]] = {"tabs": [{"title": "Третмани", "rows": [
        ["Парцела", "Датум", "Средство", "Доза", "Одговорен"],
        ["П-1", "01.04.2026", "Средство X", "2 l/ha", "МК"],
    ]}]}

    def link(file_id):
        return {"v": "отвори", "links": [f"https://drive.google.com/file/d/{file_id}/view?usp=sharing"]}

    header = ["Р.бр.", "Код", "Назив на документ", "Вид на документ", "Стандард", "Верзија", "Линк", "Статус"]
    rows = [
        ["ILIOS — Master Mapping на активни документи"],
        header,
        ["1", "PR-01", "Контрола на документи", "Процедура", "IFS", "02", link(ids["pr01"]), "Активен"],
        ["2", "PR-02", "Прием на суровини", "Процедура", "IFS", "01", "", "Активен"],
        ["3", "PR-03", "Следливост", "Процедура", "IFS", "01", "", "Активен"],
        ["4", "PR-04", "Хигиена", "Процедура", "IFS", "03", "", "Активен"],
        ["5", "GG-PR-01", "Заштита на растенија", "Процедура", "GLOBALG.A.P.", "01", "", "Активен"],
        ["6", "F-05", "Чек-листа за хигиена", "Формулар", "IFS", "01", "", "Активен"],
        ["7", "", "Евиденција на прием 2025", "Регистар", "IFS", "", "", "Активен"],
        ["8", "PR-10", "Управување со алергени", "Процедура", "IFS", "01", link(ids["outside"]), "Активен"],
        ["9", "PR-11", "Калибрација", "Процедура", "IFS", "01", link(ids["missing"]), "Активен"],
        ["10", "PR-12", "Стара процедура за отпад", "Процедура", "IFS", "01", "", "Повлечен"],
        ["11", "PR-01", "Контрола на документи (дупликат ред)", "Процедура", "IFS", "02", "", "Активен"],
        ["", "", "", "", "", "", "", ""],
    ]
    g.sheets[ids["mm"]] = {"tabs": [
        {"title": "Упатство", "rows": [["Оваа табела ги содржи само активните документи."], ["Ажурира: Квалитет"]]},
        {"title": "Мапа", "rows": rows},
    ]}
    return g, ids
