"""Клиент за Google Drive API v3 и Google Sheets API v4 — САМО ЧИТАЊЕ.

Во овој модул намерно нема ниту еден метод што создава, менува,
преместува или брише датотеки (правило 11 од точка 30).
"""
from __future__ import annotations

import random
import re
import time

import requests

from .auth import ServiceAccount

DRIVE_API = "https://www.googleapis.com/drive/v3"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
FOLDER_MIME = "application/vnd.google-apps.folder"
FILE_FIELDS = (
    "id,name,mimeType,parents,size,md5Checksum,modifiedTime,createdTime,webViewLink,"
    "owners(displayName,emailAddress),lastModifyingUser(displayName,emailAddress),"
    "shortcutDetails(targetId,targetMimeType),driveId,version,headRevisionId,trashed"
)
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
GRID_FIELDS_WITH_CHIPS = (
    "sheets(properties(title,sheetId,index,gridProperties(rowCount,columnCount)),"
    "data(startRow,rowData(values(formattedValue,hyperlink,textFormatRuns(format(link(uri))),"
    "chipRuns(chip(richLinkProperties(uri)))))))"
)
GRID_FIELDS_BASIC = (
    "sheets(properties(title,sheetId,index,gridProperties(rowCount,columnCount)),"
    "data(startRow,rowData(values(formattedValue,hyperlink,textFormatRuns(format(link(uri)))))))"
)


class GoogleApiError(Exception):
    def __init__(self, status: int, message: str, reason: str = "", url: str = ""):
        super().__init__(f"{status} {reason}: {message}".strip())
        self.status = status
        self.message = message
        self.reason = reason
        self.url = url

    @property
    def human(self) -> str:
        if self.status in (401,):
            return "Google ја одби најавата на service account-от."
        if self.status == 403:
            if self.reason in ("accessNotConfigured", "SERVICE_DISABLED") or "has not been used" in self.message:
                return "API не е вклучен во Google Cloud проектот (Drive API или Sheets API)."
            if "rate" in self.reason.lower():
                return "Пречекорена квота кај Google — обидете се подоцна."
            return "Нема пристап. Споделете го фолдерот/датотеката со e-mail адресата на service account-от."
        if self.status == 404:
            return "Не е пронајдено или service account-от нема пристап (проверете го споделувањето)."
        if self.status == 429:
            return "Пречекорена квота кај Google — обидете се подоцна."
        if self.status >= 500:
            return "Привремена грешка кај Google — обидете се повторно."
        if self.status == 0:
            return f"Нема врска со Google: {self.message}"
        return f"Грешка од Google API ({self.status}): {self.message}"


def valid_id(value: str) -> bool:
    return bool(value) and bool(_ID_RE.match(value))


def _quote_sheet(title: str) -> str:
    return "'" + title.replace("'", "''") + "'"


class GoogleClient:
    def __init__(self, account: ServiceAccount, http=None, max_retries: int = 8, sleep=time.sleep,
                 timeout: int = 60):
        self.account = account
        self.http = http or requests.Session()
        self.max_retries = max_retries
        self.sleep = sleep
        self.timeout = timeout
        self.request_count = 0

    @property
    def service_account_email(self) -> str:
        return self.account.email

    # ---------------------------------------------------------------- основа
    def _call(self, url: str, params: dict | None = None, raw: bool = False, max_bytes: int | None = None):
        attempt = 0
        refreshed = False
        while True:
            token = self.account.access_token()
            self.request_count += 1
            try:
                resp = self.http.request(
                    "GET", url, params=params, headers={"Authorization": f"Bearer {token}"},
                    timeout=self.timeout, stream=raw,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    self._backoff(attempt)
                    attempt += 1
                    continue
                raise GoogleApiError(0, exc.__class__.__name__, url=url) from exc
            status = resp.status_code
            if status == 401 and not refreshed:
                self.account.invalidate()
                refreshed = True
                continue
            reason, message = "", ""
            if status >= 400:
                reason, message = self._error_details(resp)
                retryable = status in (429, 500, 502, 503, 504) or (
                    status == 403 and reason in ("rateLimitExceeded", "userRateLimitExceeded")
                )
                if retryable and attempt < self.max_retries:
                    self._backoff(attempt)
                    attempt += 1
                    continue
                raise GoogleApiError(status, message, reason, url)
            if raw:
                return self._read_limited(resp, max_bytes)
            return resp.json()

    def _backoff(self, attempt: int) -> None:
        self.sleep(min(2 ** attempt, 32) + random.random())

    @staticmethod
    def _error_details(resp) -> tuple[str, str]:
        try:
            err = resp.json().get("error", {})
        except ValueError:
            return "", (resp.text or "")[:300]
        if isinstance(err, str):
            return err, err
        reason = ""
        errors = err.get("errors") or []
        if errors and isinstance(errors, list):
            reason = errors[0].get("reason", "")
        if not reason:
            for d in err.get("details", []) or []:
                if isinstance(d, dict) and d.get("reason"):
                    reason = d["reason"]
                    break
        return reason or err.get("status", ""), err.get("message", "")

    @staticmethod
    def _read_limited(resp, max_bytes: int | None) -> bytes:
        chunks, total = [], 0
        for chunk in resp.iter_content(chunk_size=256 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                resp.close()
                raise GoogleApiError(413, f"Датотеката е поголема од {max_bytes // (1024 * 1024)} MB.", "tooLarge")
            chunks.append(chunk)
        return b"".join(chunks)

    # ---------------------------------------------------------------- Drive
    def get_file(self, file_id: str, fields: str = FILE_FIELDS) -> dict:
        if not valid_id(file_id):
            raise GoogleApiError(400, "Неважечки ID на датотека.", "invalidId")
        return self._call(f"{DRIVE_API}/files/{file_id}", {"fields": fields, "supportsAllDrives": "true"})

    def iter_children(self, folder_id: str, drive_id: str | None = None):
        if not valid_id(folder_id):
            raise GoogleApiError(400, "Неважечки ID на фолдер.", "invalidId")
        params = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": f"nextPageToken,incompleteSearch,files({FILE_FIELDS})",
            "pageSize": 1000,
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
            "orderBy": "folder,name",
        }
        if drive_id:
            params.update({"corpora": "drive", "driveId": drive_id})
        while True:
            data = self._call(f"{DRIVE_API}/files", params)
            yield from data.get("files", [])
            token = data.get("nextPageToken")
            if not token:
                break
            params = dict(params, pageToken=token)

    def download(self, file_id: str, max_bytes: int) -> bytes:
        if not valid_id(file_id):
            raise GoogleApiError(400, "Неважечки ID на датотека.", "invalidId")
        return self._call(f"{DRIVE_API}/files/{file_id}", {"alt": "media", "supportsAllDrives": "true"},
                          raw=True, max_bytes=max_bytes)

    def export(self, file_id: str, mime_type: str, max_bytes: int) -> bytes:
        """Извоз на Google Docs/Sheets (на пр. во PDF). Само читање; Google дозволува до 10 MB."""
        if not valid_id(file_id):
            raise GoogleApiError(400, "Неважечки ID на датотека.", "invalidId")
        return self._call(f"{DRIVE_API}/files/{file_id}/export", {"mimeType": mime_type},
                          raw=True, max_bytes=max_bytes)

    # ---------------------------------------------------------------- Sheets
    def spreadsheet_tabs(self, spreadsheet_id: str) -> list[dict]:
        data = self._call(
            f"{SHEETS_API}/{spreadsheet_id}",
            {"fields": "sheets(properties(title,sheetId,index,hidden,gridProperties(rowCount,columnCount)))"},
        )
        return [s["properties"] for s in data.get("sheets", [])]

    def sheet_grids(self, spreadsheet_id: str, titles: list[str], max_rows: int = 5000,
                    max_col: str = "AZ") -> dict[str, list[list[dict]]]:
        """Еден повик за повеќе табови. Враќа {таб: [[{"v": текст, "links": [uri]}]]}.
        Ги собира хиперлинковите, линковите во дел од текстот и smart chips."""
        params = {
            "ranges": [f"{_quote_sheet(t)}!A1:{max_col}{max_rows}" for t in titles],
            "includeGridData": "true",
            "fields": GRID_FIELDS_WITH_CHIPS,
        }
        try:
            data = self._call(f"{SHEETS_API}/{spreadsheet_id}", params)
        except GoogleApiError as exc:
            if exc.status == 400 and "chip" in (exc.message or "").lower():
                params["fields"] = GRID_FIELDS_BASIC
                data = self._call(f"{SHEETS_API}/{spreadsheet_id}", params)
            else:
                raise
        result: dict[str, list[list[dict]]] = {}
        for sheet in data.get("sheets", []):
            title = (sheet.get("properties") or {}).get("title", "")
            rows: list[list[dict]] = []
            for block in sheet.get("data", []) or []:
                for row in block.get("rowData", []) or []:
                    out = []
                    for cell in row.get("values", []) or []:
                        links = []
                        if cell.get("hyperlink"):
                            links.append(cell["hyperlink"])
                        for run in cell.get("textFormatRuns", []) or []:
                            uri = ((run.get("format") or {}).get("link") or {}).get("uri")
                            if uri:
                                links.append(uri)
                        for run in cell.get("chipRuns", []) or []:
                            uri = ((run.get("chip") or {}).get("richLinkProperties") or {}).get("uri")
                            if uri:
                                links.append(uri)
                        out.append({"v": cell.get("formattedValue", "") or "", "links": list(dict.fromkeys(links))})
                    rows.append(out)
            result[title] = rows
        return result

    def validation_lists(self, spreadsheet_id: str, range_a1: str) -> list[list[str]]:
        """Опциите на паѓачките менија (валидација на податоци) во опсегот — САМО ЧИТАЊЕ.
        ONE_OF_LIST: самите вредности; ONE_OF_RANGE: опсегот се чита посебно."""
        data = self._call(f"{SHEETS_API}/{spreadsheet_id}", {
            "ranges": [range_a1], "includeGridData": "true",
            "fields": "sheets(data(rowData(values(dataValidation(condition(type,values(userEnteredValue)))))))"})
        found: dict[tuple, list[str]] = {}
        for sheet in data.get("sheets", []):
            for block in sheet.get("data", []) or []:
                for row in block.get("rowData", []) or []:
                    for cell in row.get("values", []) or []:
                        cond = (cell.get("dataValidation") or {}).get("condition") or {}
                        vals = tuple(v.get("userEnteredValue", "") for v in cond.get("values", []) or [])
                        if cond.get("type") == "ONE_OF_LIST":
                            found[("list", vals)] = list(vals)
                        elif cond.get("type") == "ONE_OF_RANGE" and vals:
                            found[("range", vals)] = []
        tab = range_a1.rsplit("!", 1)[0] if "!" in range_a1 else None
        out = []
        for (kind, vals), values in found.items():
            if kind == "range":
                ref = vals[0].lstrip("=")
                if "!" not in ref and tab:          # опсег без таб: Sheets би го читал од првиот таб
                    ref = f"{tab}!{ref}"
                rows = self.values_batch(spreadsheet_id, [ref])[0]
                values = [str(c).strip() for r in rows for c in r if str(c).strip()]
            out.append(values)
        return out

    def values_batch(self, spreadsheet_id: str, ranges: list[str]) -> list[list[list[str]]]:
        """Еден повик за повеќе опсези (заштеда на квотата на Sheets API)."""
        data = self._call(
            f"{SHEETS_API}/{spreadsheet_id}/values:batchGet",
            {"ranges": ranges, "majorDimension": "ROWS", "valueRenderOption": "FORMATTED_VALUE"},
        )
        return [vr.get("values", []) for vr in data.get("valueRanges", [])]

    def sheet_profiles_raw(self, spreadsheet_id: str, titles: list[str], head_rows: int = 40):
        """За секој таб: првите редови и бројот на пополнети редови во колона A."""
        ranges = []
        for t in titles:
            ranges.append(f"{_quote_sheet(t)}!A1:AZ{head_rows}")
            ranges.append(f"{_quote_sheet(t)}!A:A")
        values = self.values_batch(spreadsheet_id, ranges)
        out = {}
        for i, t in enumerate(titles):
            head = values[2 * i] if 2 * i < len(values) else []
            col_a = values[2 * i + 1] if 2 * i + 1 < len(values) else []
            out[t] = (head, len(col_a))
        return out
