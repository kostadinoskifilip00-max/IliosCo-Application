"""Initial System Discovery (точка 3): 10 чекори, само читање.

Резултатот е снимка во базата (discovery_items, discovery_mapping_rows,
discovery_findings) и извештај што корисникот мора да го потврди.
Ако нешто не може да се прочита, тоа се пријавува — не се претпоставува.
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from collections import Counter, defaultdict, deque

from .. import audit, db
from ..google.client import GoogleApiError
from . import analysis as A
from . import mapping as M

log = logging.getLogger(__name__)

FINDING_CATEGORIES = {
    "mapping": "Master Mapping",
    "unmapped_document": "Документи без мапирање",
    "mapping_without_document": "Записи без соодветен документ",
    "duplicate": "Потенцијални дупликати",
    "inconsistency": "Неусогласени кодови и називи",
    "needs_review": "Документи што бараат проверка",
    "register_form": "Регистри и формулари",
    "automation": "Предложени автоматизации",
    "limitation": "Технички ограничувања",
}
MATCH_LABELS = {
    "link": "Поврзано преку линк",
    "code": "Поврзано преку код",
    "title": "Поврзано преку назив",
    "ambiguous": "Двосмислено",
    "outside_root": "Линк надвор од коренот",
    "inaccessible": "Линк без пристап",
    "not_found": "Нема соодветен документ",
    "no_key": "Ред без код, назив и линк",
}
MAX_FINDINGS = 3000
# (извор, поставка за датотеката, префикс на поставките за читање)
MAPPING_SOURCES = (("ifs", "drive.master_mapping_file_id", "mapping"),
                   ("globalgap", "drive.gg_mapping_file_id", "gg_mapping"))
SOURCE_LABELS = {"ifs": "IFS Food v8", "globalgap": "GlobalG.A.P."}
MAPPING_TITLES = {"ifs": "Master Mapping", "globalgap": "Master Mapping (GlobalG.A.P.)"}
PHASES = (
    "Поврзување со коренскиот фолдер",
    "Читање на структурата на фолдерите",
    "Читање на Master Mapping",
    "Поврзување на записите со документите",
    "Профилирање на регистри и формулари",
    "Анализа на дупликати и неусогласености",
    "Подготовка на извештајот",
)


def plural(n: int, one: str, many: str) -> str:
    """Македонска множина: 1, 21, 31… → еднина; останатите → множина."""
    return f"{n} {one if n % 10 == 1 and n % 100 != 11 else many}"


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _ts(value: str | None):
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class DiscoveryFailed(Exception):
    """Грешка што го запира Discovery (порака за корисникот)."""


class Engine:
    def __init__(self, conn, client, run_id: int, settings: dict, actor: dict | None = None,
                 clock=time.monotonic):
        self.conn = conn
        self.client = client
        self.run_id = run_id
        self.s = settings
        self.actor = actor
        self.clock = clock
        self.items: list[dict] = []
        self.items_by_id: dict[str, dict] = {}
        self.findings: list[dict] = []
        self.mapping_rows: list[dict] = []
        self.mapping_infos: dict[str, dict] = {}
        self.mapping_file_id: str | None = None
        self.mapping_file_ids: set[str] = set()
        self.read_errors = 0
        self.cap_reached = False
        self.depth_limited = 0
        self.profiled = 0
        self._last_beat = 0.0
        self._t0 = clock()
        self.code_pattern = A.compile_code_pattern(self.s.get("discovery.code_regex"))

    # ---------------------------------------------------------------- помошни
    def _update_run(self, **fields):
        cols = ", ".join(f"{k} = %s" for k in fields)
        values = [db.jsonb(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
        db.execute(f"UPDATE discovery_runs SET {cols} WHERE id = %s", (*values, self.run_id), conn=self.conn)

    def _beat(self, phase: str, force: bool = False, **extra):
        now = self.clock()
        if not force and now - self._last_beat < 2.0:
            return
        self._last_beat = now
        progress = {"phase": phase, "folders": sum(1 for i in self.items if i["kind"] == "folder"),
                    "files": sum(1 for i in self.items if i["kind"] != "folder"), **extra}
        self._update_run(heartbeat_at=utcnow(), progress=progress)

    def _finding(self, category: str, severity: str, title: str, detail: str | None = None,
                 file_ids=(), row_ids=(), data: dict | None = None):
        self.findings.append({
            "category": category, "severity": severity, "title": title, "detail": detail,
            "file_ids": list(file_ids), "row_keys": list(row_ids), "data": data or {},
        })

    # ---------------------------------------------------------------- тек
    def run(self) -> None:
        try:
            self._update_run(status="running", started_at=utcnow(), heartbeat_at=utcnow(),
                             progress={"phase": "Поврзување со коренскиот фолдер"})
            self._connect_root()
            self._traverse()
            self._read_mapping()
            self._profile_tables()
            self._analyse()
            self._store_findings()
            self._finish()
        except Exception as exc:  # noqa: BLE001 — секоја грешка се евидентира
            self._fail(exc)

    def _connect_root(self):
        root_id = self.s["drive.root_folder_id"]
        try:
            root = self.client.get_file(root_id)
        except GoogleApiError as exc:
            raise DiscoveryFailed(f"Коренскиот фолдер не може да се отвори: {exc.human}") from exc
        if root.get("mimeType") != "application/vnd.google-apps.folder":
            raise DiscoveryFailed("Внесениот ID не е фолдер. Во Поставки внесете го линкот до коренскиот фолдер.")
        self.root = root
        self.drive_id = root.get("driveId")
        self._update_run(root_folder_name=root.get("name"))
        item = self._item_from(root, None, "", 0)
        self.items.append(item)
        self.items_by_id[root["id"]] = item

    def _item_from(self, f: dict, parent_id: str | None, parent_path: str, depth: int) -> dict:
        kind = A.kind_of(f.get("mimeType", ""))
        name = f.get("name") or "(без име)"
        owners = f.get("owners") or []
        lm = f.get("lastModifyingUser") or {}
        return {
            "drive_file_id": f["id"],
            "parent_drive_id": parent_id,
            "name": name,
            "mime_type": f.get("mimeType", ""),
            "kind": kind,
            "path": f"{parent_path}/{name}",
            "depth": depth,
            "size_bytes": int(f["size"]) if f.get("size") else None,
            "md5": f.get("md5Checksum"),
            "drive_version": int(f["version"]) if f.get("version") else None,
            "head_revision_id": f.get("headRevisionId"),
            "modified_at": _ts(f.get("modifiedTime")),
            "created_at_drive": _ts(f.get("createdTime")),
            "web_view_link": f.get("webViewLink"),
            "owner_email": owners[0].get("emailAddress") if owners else None,
            "last_modified_by": lm.get("displayName") or lm.get("emailAddress"),
            "shortcut_target_id": (f.get("shortcutDetails") or {}).get("targetId"),
            "shared_drive_id": f.get("driveId"),
            "extracted_code": None if kind in ("folder", "shortcut") else A.extract_code(name, self.code_pattern),
            "category": None if kind in ("folder", "shortcut") else A.classify(name, kind),
            "profile": None,
            "error": None,
        }

    _ITEM_COLS = ("drive_file_id", "parent_drive_id", "name", "mime_type", "kind", "path", "depth", "size_bytes",
                  "md5", "drive_version", "head_revision_id", "modified_at", "created_at_drive", "web_view_link",
                  "owner_email", "last_modified_by", "shortcut_target_id", "shared_drive_id", "extracted_code",
                  "category", "profile", "error")

    def _insert_items(self, items: list[dict]):
        if not items:
            return
        cols = ", ".join(("run_id",) + self._ITEM_COLS)
        ph = ", ".join(["%s"] * (len(self._ITEM_COLS) + 1))
        sql = f"INSERT INTO discovery_items ({cols}) VALUES ({ph})"
        with self.conn.transaction():
            cur = self.conn.cursor()
            cur.executemany(sql, [
                (self.run_id, *[db.jsonb(it[c]) if c == "profile" and it[c] is not None else it[c]
                                for c in self._ITEM_COLS])
                for it in items
            ])

    def _traverse(self):
        max_items = int(self.s.get("discovery.max_items") or 20000)
        max_depth = int(self.s.get("discovery.max_depth") or 30)
        root = self.items[0]
        self._insert_items([root])
        queue = deque([(root["drive_file_id"], root["path"], 0)])
        while queue and not self.cap_reached:
            folder_id, path, depth = queue.popleft()
            batch = []
            try:
                for f in self.client.iter_children(folder_id, drive_id=self.drive_id):
                    if f["id"] in self.items_by_id:
                        continue  # датотека со повеќе родители — веќе е запишана
                    if len(self.items) >= max_items:
                        self.cap_reached = True
                        break
                    item = self._item_from(f, folder_id, path, depth + 1)
                    self.items.append(item)
                    self.items_by_id[f["id"]] = item
                    batch.append(item)
                    if item["kind"] == "folder":
                        if depth + 1 < max_depth:
                            queue.append((f["id"], item["path"], depth + 1))
                        else:
                            self.depth_limited += 1
            except GoogleApiError as exc:
                self.read_errors += 1
                folder = self.items_by_id.get(folder_id)
                if folder is not None:
                    folder["error"] = f"Содржината не може да се прочита: {exc.human}"
                    db.execute("UPDATE discovery_items SET error = %s WHERE run_id = %s AND drive_file_id = %s",
                               (folder["error"], self.run_id, folder_id), conn=self.conn)
            self._insert_items(batch)
            self._beat("Читање на структурата на фолдерите")
        self._beat("Читање на структурата на фолдерите", force=True)

    # ---------------------------------------------------------------- Master Mapping
    def _files(self) -> list[dict]:
        return [i for i in self.items if i["kind"] not in ("folder", "shortcut")]

    def _read_mapping(self):
        # IFS е постојната мапа (стари поставки); GlobalG.A.P. се чита само ако е избрана во Поставки.
        self.mapping_file_ids = {fid for fid in (
            (self.s.get(key) or "").strip() for _src, key, _p in MAPPING_SOURCES) if fid}
        for source, file_key, prefix in MAPPING_SOURCES:
            mm_id = (self.s.get(file_key) or "").strip()
            if source == "ifs" or mm_id:
                self._read_source(source, mm_id, prefix)

    def _read_source(self, source: str, mm_id: str, prefix: str):
        lbl = MAPPING_TITLES[source]
        self._beat(f"Читање на {lbl}", force=True)
        source_note = "избрана во Поставки"
        if mm_id:
            mm = self.items_by_id.get(mm_id)
            if mm is None:
                try:
                    f = self.client.get_file(mm_id)
                    mm = self._item_from(f, None, "(надвор од коренскиот фолдер)", 0)
                    source_note = "избрана во Поставки, надвор од коренскиот фолдер"
                except GoogleApiError as exc:
                    self.mapping_infos[source] = {"status": "unreadable", "error": exc.human}
                    self._finding("mapping", "critical", f"{lbl} не може да се отвори",
                                  f"Датотеката од Поставки не е достапна: {exc.human}", [mm_id])
                    return
        else:
            # Табела што е веќе избрана за друг извор (на пр. GlobalG.A.P.) не е кандидат.
            cands = [i for i in self._files() if M.is_mapping_candidate(i["name"], i["kind"])
                     and i["drive_file_id"] not in self.mapping_file_ids]
            if not cands:
                self.mapping_infos[source] = {"status": "not_found"}
                self._finding("mapping", "critical", "Master Mapping не е пронајдена",
                              "Ниту една табела под коренот не се вика „Master Mapping“. "
                              "Внесете ја датотеката во Поставки и пуштете Discovery повторно.")
                return
            if len(cands) > 1:
                self.mapping_infos[source] = {"status": "ambiguous", "candidates": [c["drive_file_id"] for c in cands]}
                self._finding("mapping", "critical", f"Пронајдени се {len(cands)} кандидати за Master Mapping",
                              "Апликацијата не избира сама. Изберете ја вистинската табела во Поставки.",
                              [c["drive_file_id"] for c in cands])
                return
            mm = cands[0]
            source_note = "пронајдена автоматски по името — потврдете ја во Поставки"
        if source == "ifs":
            self.mapping_file_id = mm["drive_file_id"]
        self.mapping_file_ids.add(mm["drive_file_id"])
        cfg = {"sheet_title": self.s.get(f"{prefix}.sheet_title"), "header_row": self.s.get(f"{prefix}.header_row"),
               "columns": self.s.get(f"{prefix}.columns") or {}}
        try:
            if mm["kind"] == "gsheet":
                tabs_meta = self.client.spreadsheet_tabs(mm["drive_file_id"])
                titles = [t["title"] for t in tabs_meta][:30]
                grids = self.client.sheet_grids(mm["drive_file_id"], titles)
                hidden = {t["title"] for t in tabs_meta if t.get("hidden")}
                tabs = [{"title": t, "hidden": t in hidden, "rows": grids.get(t, [])} for t in titles]
                fmt = "Google Sheet"
            elif mm["mime_type"] in A.XLSX_MIMES:
                limit = int(self.s.get("discovery.max_excel_mb") or 15) * 1024 * 1024
                data = self.client.download(mm["drive_file_id"], max_bytes=limit)
                tabs = M.xlsx_to_tabs(data)
                fmt = "Excel"
            else:
                self.mapping_infos[source] = {"status": "unsupported", "name": mm["name"]}
                self._finding("mapping", "critical", f"Форматот на {lbl} не е поддржан",
                              f"„{mm['name']}“ ({mm['mime_type']}). Поддржани се Google Sheet и .xlsx.",
                              [mm["drive_file_id"]])
                return
        except GoogleApiError as exc:
            self.read_errors += 1
            self.mapping_infos[source] = {"status": "unreadable", "error": exc.human}
            self._finding("mapping", "critical", f"{lbl} не може да се прочита", exc.human,
                          [mm["drive_file_id"]])
            return
        except Exception as exc:  # noqa: BLE001 — оштетена Excel датотека и сл.
            self.mapping_infos[source] = {"status": "unreadable", "error": str(exc)[:300]}
            self._finding("mapping", "critical", f"{lbl} не може да се прочита",
                          f"Датотеката не може да се отвори: {exc.__class__.__name__}.", [mm["drive_file_id"]])
            return

        parsed = M.parse_mapping(tabs, cfg)
        rows = parsed["rows"]
        for r in rows:
            r["source"] = source
        files = [f for f in self._files() if f["drive_file_id"] not in self.mapping_file_ids]
        self._beat("Поврзување на записите со документите", force=True)
        M.match_rows(rows, files)
        self._resolve_unknown_links(rows)
        self.mapping_rows += rows
        self.mapping_infos[source] = {
            "status": "parsed",
            "file_id": mm["drive_file_id"],
            "name": mm["name"],
            "path": mm["path"],
            "format": fmt,
            "source_note": source_note,
            "web_view_link": mm.get("web_view_link"),
            "tabs": parsed["tabs"],
            "rows": len(rows),
            "match": dict(Counter(r["match_status"] for r in rows)),
        }
        self._insert_mapping_rows(rows)
        if not rows:
            self._finding("mapping", "critical", f"Во {lbl} не се препознаени редови со документи",
                          "Проверете го табот и редот со заглавија во Поставки.", [mm["drive_file_id"]])
        for tab in parsed["tabs"]:
            if tab["status"] in ("no_header", "no_roles"):
                self._finding("mapping", "info", f"Табот „{tab['title']}“ не е прочитан како мапа", tab.get("note"),
                              [mm["drive_file_id"]], data={"tab": tab["title"], "source": source})
            elif tab["status"] == "parsed" and tab["roles_source"] == "suggested":
                self._finding("mapping", "warning", f"Колоните во „{tab['title']}“ се препознаени автоматски",
                              "Значењето на колоните е предлог. Потврдете го или поправете го во Поставки.",
                              [mm["drive_file_id"]], data={"tab": tab["title"], "roles": tab["roles"],
                                                           "source": source})
        if source_note.startswith("пронајдена автоматски"):
            self._finding("mapping", "warning", "Master Mapping е пронајдена по името",
                          f"Користена е „{mm['name']}“. Потврдете ја во Поставки.", [mm["drive_file_id"]])

    def _resolve_unknown_links(self, rows: list[dict]):
        checks = 0
        cache: dict[str, tuple[str, str]] = {}
        for row in rows:
            if row["match_status"] != "unknown_link":
                continue
            fid = row["candidates"][0]
            if fid not in cache:
                if checks >= 200:
                    cache[fid] = ("inaccessible", "Не е проверено (премногу линкови надвор од коренот).")
                else:
                    checks += 1
                    try:
                        f = self.client.get_file(fid, fields="id,name,mimeType,trashed,webViewLink")
                        state = "во корпа" if f.get("trashed") else "надвор од коренскиот фолдер"
                        cache[fid] = ("outside_root", f"Линкот води кон „{f.get('name')}“ ({state}).")
                    except GoogleApiError as exc:
                        cache[fid] = ("inaccessible", f"Линкот не може да се отвори: {exc.human}")
            row["match_status"], extra = cache[fid]
            row["note"] = " ".join(x for x in (row.get("note"), extra) if x)

    def _insert_mapping_rows(self, rows: list[dict]):
        if not rows:
            return
        sql = """
            INSERT INTO discovery_mapping_rows
              (run_id, source, sheet_title, row_number, cells, links, code, title, doc_type, standard, version,
               responsible, status, match_status, matched_drive_file_id, candidates, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
        """
        with self.conn.transaction():
            for r in rows:
                rid = self.conn.execute(sql, (
                    self.run_id, r["source"], r["sheet_title"], r["row_number"], db.jsonb(r["cells"]), db.jsonb(r["links"]),
                    r["code"], r["title"], r["doc_type"], r["standard"], r["version"], r["responsible"],
                    r["status"], r["match_status"], r["matched_drive_file_id"], db.jsonb(r["candidates"]),
                    r["note"],
                )).fetchone()["id"]
                r["id"] = rid

    # ---------------------------------------------------------------- регистри
    def _profile_tables(self):
        limit = int(self.s.get("discovery.register_profile_limit") or 100)
        max_bytes = int(self.s.get("discovery.max_excel_mb") or 15) * 1024 * 1024
        cands = [i for i in self._files()
                 if i["kind"] in ("gsheet", "excel") and i["drive_file_id"] not in self.mapping_file_ids
                 and i["category"] in ("register", "form", "table", "plan", "record")]
        cands.sort(key=lambda i: (i["category"] != "register", i["category"] != "form", i["path"]))
        skipped = cands[limit:]
        for n, item in enumerate(cands[:limit], start=1):
            self._beat("Профилирање на регистри и формулари", done=n, total=min(len(cands), limit))
            try:
                if item["kind"] == "gsheet":
                    meta = self.client.spreadsheet_tabs(item["drive_file_id"])
                    titles = [t["title"] for t in meta][:10]
                    raw = self.client.sheet_profiles_raw(item["drive_file_id"], titles)
                    tabs = []
                    for t in titles:
                        head, count = raw.get(t, ([], 0))
                        prof = A.profile_table(head, count)
                        prof["title"] = t
                        tabs.append(prof)
                    profile = {"source": "gsheet", "tabs": tabs, "tab_count": len(meta)}
                elif item["mime_type"] in A.XLSX_MIMES:
                    if item["size_bytes"] and item["size_bytes"] > max_bytes:
                        item["error"] = "Датотеката е преголема за читање во Discovery."
                        self._save_item_profile(item)
                        continue
                    data = self.client.download(item["drive_file_id"], max_bytes=max_bytes)
                    profile = {"source": "xlsx", "tabs": M.xlsx_profiles(data)}
                else:
                    item["error"] = "Стар формат (.xls/.ods) — не се чита; препорака: конверзија во .xlsx или Google Sheet."
                    self._save_item_profile(item)
                    continue
                item["profile"] = profile
                self.profiled += 1
            except GoogleApiError as exc:
                self.read_errors += 1
                item["error"] = f"Не може да се прочита: {exc.human}"
            except Exception as exc:  # noqa: BLE001 — оштетена датотека
                self.read_errors += 1
                item["error"] = f"Не може да се прочита ({exc.__class__.__name__})."
            self._save_item_profile(item)
        if skipped:
            self._finding("limitation", "info", f"{plural(len(skipped), 'табела не е профилирана', 'табели не се профилирани')}",
                          f"Профилирани се првите {limit} (поставка „Најмногу регистри за профилирање“).",
                          [i["drive_file_id"] for i in skipped][:500])

    def _save_item_profile(self, item: dict):
        db.execute(
            "UPDATE discovery_items SET profile = %s, error = %s WHERE run_id = %s AND drive_file_id = %s",
            (db.jsonb(item["profile"]) if item["profile"] is not None else None, item["error"],
             self.run_id, item["drive_file_id"]),
            conn=self.conn,
        )

    # ---------------------------------------------------------------- анализа
    def _analyse(self):
        self._beat("Анализа на дупликати и неусогласености", force=True)
        files = self._files()
        archive_ids = {i["drive_file_id"] for i in self.items if A.looks_archived(i["path"])}

        # --- документи без мапирање
        parsed_sources = [src for src, info in self.mapping_infos.items() if info.get("status") == "parsed"]
        if parsed_sources:
            mapped = {r["matched_drive_file_id"] for r in self.mapping_rows if r["matched_drive_file_id"]}
            mapped |= {c for r in self.mapping_rows if r["match_status"] == "ambiguous" for c in r["candidates"]}
            groups: dict[str, list[str]] = defaultdict(list)
            for f in files:
                if f["drive_file_id"] in mapped or f["drive_file_id"] in self.mapping_file_ids:
                    continue
                key = "archive" if f["drive_file_id"] in archive_ids else f["category"]
                groups[key].append(f["drive_file_id"])
            for key, ids in sorted(groups.items(), key=lambda kv: -len(kv[1])):
                if key == "archive":
                    self._finding("unmapped_document", "info", f"{plural(len(ids), 'датотека', 'датотеки')} во архивски фолдери",
                                  "Се очекува да не се во Master Mapping; проверете дали се навистина историски.",
                                  ids, data={"group": "archive"})
                else:
                    controlled = key in A.CONTROLLED_CATEGORIES
                    self._finding(
                        "unmapped_document", "warning" if controlled else "info",
                        f"{A.CATEGORY_LABELS.get(key, key)}: {len(ids)} без мапирање",
                        ("Веројатно контролирани документи што недостасуваат во Master Mapping — потребна е проверка."
                         if controlled else "Најверојатно записи или работни табели; проверете дали треба да се мапираат."),
                        ids, data={"group": key},
                    )

            for source in parsed_sources:
                src_rows = [r for r in self.mapping_rows if r["source"] == source]
                lbl = MAPPING_TITLES[source]
                sfx = f" ({SOURCE_LABELS[source]})" if len(parsed_sources) > 1 else ""
                # --- записи без соодветен документ
                by_status: dict[str, list[dict]] = defaultdict(list)
                for r in src_rows:
                    by_status[r["match_status"]].append(r)
                for status, sev in (("not_found", "warning"), ("inaccessible", "warning"),
                                    ("outside_root", "info"), ("ambiguous", "warning"), ("no_key", "info")):
                    rows = by_status.get(status) or []
                    if rows:
                        self._finding("mapping_without_document", sev, f"{MATCH_LABELS[status]}: {plural(len(rows), 'ред', 'редови')}{sfx}",
                                      None, row_ids=[r["id"] for r in rows], data={"status": status})

                # --- неактивни документи во Master Mapping (точка 4)
                inactive = [r for r in src_rows if M.is_inactive_status(r.get("status"))]
                if inactive:
                    self._finding("mapping", "warning",
                                  f"{lbl} содржи {plural(len(inactive), 'неактивен ред', 'неактивни редови')}",
                                  "Според точка 4, Master Mapping треба да содржи само активни документи.",
                                  row_ids=[r["id"] for r in inactive])

                # --- дупликати во Master Mapping
                by_code: dict[str, list[dict]] = defaultdict(list)
                for r in src_rows:
                    if r.get("code"):
                        by_code[A.translit_code(r["code"])].append(r)
                for code, rows in by_code.items():
                    if len(rows) > 1:
                        self._finding("duplicate", "warning", f"Ист код во повеќе редови на {lbl}: {rows[0]['code']}",
                                      None, row_ids=[r["id"] for r in rows], data={"kind": "mapping_code", "code": code})
                by_file: dict[str, list[dict]] = defaultdict(list)
                for r in src_rows:
                    if r["matched_drive_file_id"]:
                        by_file[r["matched_drive_file_id"]].append(r)
                for fid, rows in by_file.items():
                    if len(rows) > 1:
                        self._finding("duplicate", "warning", f"{len(rows)} редови во {lbl} водат кон иста датотека",
                                      None, [fid], [r["id"] for r in rows], data={"kind": "mapping_same_file"})

            # --- ист код во двете Master Mapping табели
            codes_by_source: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
            for r in self.mapping_rows:
                if r.get("code"):
                    codes_by_source[A.translit_code(r["code"])][r["source"]].append(r)
            for code, by_src in codes_by_source.items():
                if len(by_src) > 1:
                    rows = [r for src_list in by_src.values() for r in src_list]
                    self._finding("duplicate", "warning", f"Ист код во IFS и GlobalG.A.P. Master Mapping: {rows[0]['code']}",
                                  "Проверете дали е ист документ за двата стандарди или два различни документи со ист код.",
                                  row_ids=[r["id"] for r in rows], data={"kind": "mapping_cross_source", "code": code})

            # --- неусогласености меѓу редот и датотеката
            for r in self.mapping_rows:
                f = self.items_by_id.get(r["matched_drive_file_id"] or "")
                if not f:
                    continue
                fname = A.normalize_name(f["name"])
                if r.get("title"):
                    t = A.normalize_text(r["title"])
                    if t and t not in fname and fname not in t:
                        self._finding("inconsistency", "info", "Називот во Master Mapping се разликува од името на датотеката",
                                      f"Мапа: „{r['title']}“ — датотека: „{f['name']}“.", [f["drive_file_id"]],
                                      [r["id"]], data={"kind": "title"})
                if r.get("code") and r["match_status"] in ("link", "title") and not A.code_in_name(r["code"], f["name"]):
                    self._finding("inconsistency", "info", "Кодот од Master Mapping го нема во името на датотеката",
                                  f"Код „{r['code']}“ — датотека: „{f['name']}“.", [f["drive_file_id"]], [r["id"]],
                                  data={"kind": "code_not_in_name"})
                mv, fv = A.normalize_version(r.get("version")), A.version_in_name(f["name"])
                if mv and fv and mv != fv:
                    self._finding("inconsistency", "warning", "Можна неусогласеност на верзијата",
                                  f"Мапа: верзија {r['version']} — името на датотеката упатува на верзија {fv}.",
                                  [f["drive_file_id"]], [r["id"]], data={"kind": "version"})

        # --- идентична содржина (md5)
        by_md5: dict[str, list[dict]] = defaultdict(list)
        for f in files:
            if f["md5"]:
                by_md5[f["md5"]].append(f)
        md5_dupe_ids = set()
        for group in by_md5.values():
            if len(group) > 1:
                md5_dupe_ids |= {g["drive_file_id"] for g in group}
                self._finding("duplicate", "warning", f"Идентична содржина: {len(group)} датотеки ({group[0]['name']})",
                              "Истата датотека постои на повеќе места.", [g["drive_file_id"] for g in group],
                              data={"kind": "md5"})
        # --- исто име на различни места
        by_name: dict[str, list[dict]] = defaultdict(list)
        for f in files:
            by_name[A.normalize_name(f["name"])].append(f)
        for group in by_name.values():
            if len(group) > 1 and not {g["drive_file_id"] for g in group} <= md5_dupe_ids:
                self._finding("duplicate", "info", f"Исто име на {len(group)} места: {group[0]['name']}", None,
                              [g["drive_file_id"] for g in group], data={"kind": "name"})
        # --- ист код во повеќе датотеки
        by_fcode: dict[str, list[dict]] = defaultdict(list)
        for f in files:
            if f["extracted_code"]:
                by_fcode[A.translit_code(f["extracted_code"])].append(f)
        for group in by_fcode.values():
            ids = {g["drive_file_id"] for g in group}
            if len(group) > 1 and not ids <= md5_dupe_ids:
                active = [g for g in group if g["drive_file_id"] not in archive_ids]
                sev = "warning" if len(active) > 1 else "info"
                self._finding("duplicate", sev, f"Кодот {group[0]['extracted_code']} се појавува во {len(group)} датотеки",
                              "Можна стара верзија во активна структура или различни документи со ист код.",
                              [g["drive_file_id"] for g in group], data={"kind": "code"})
        # --- различен запис на ист код и мешани писма
        variants: dict[str, set[str]] = defaultdict(set)
        variant_files: dict[str, list[str]] = defaultdict(list)
        for f in files:
            if f["extracted_code"]:
                key = A.translit_code(f["extracted_code"])
                variants[key].add(f["extracted_code"])
                variant_files[key].append(f["drive_file_id"])
        for r in self.mapping_rows:
            if r.get("code"):
                variants[A.translit_code(r["code"])].add(r["code"])
        for key, spellings in variants.items():
            if len(spellings) > 1:
                scripts = {"cyr" if "cyr" in A.code_scripts(s) else "lat" for s in spellings}
                detail = "Истиот код е напишан на " + ("кирилица и латиница" if len(scripts) > 1 else "различни начини")
                self._finding("inconsistency", "warning", f"Различен запис на ист код: {', '.join(sorted(spellings))}",
                              detail + ".", variant_files.get(key, [])[:50], data={"kind": "code_variants"})
        mixed = sorted({f["extracted_code"] for f in files if f["extracted_code"] and A.is_mixed_script(f["extracted_code"])}
                       | {r["code"] for r in self.mapping_rows if r.get("code") and A.is_mixed_script(r["code"])})
        for code in mixed:
            ids = [f["drive_file_id"] for f in files if f["extracted_code"] == code]
            rows = [r["id"] for r in self.mapping_rows if r.get("code") == code]
            self._finding("inconsistency", "warning", f"Кодот „{code}“ содржи и кирилични и латинични букви",
                          "Буквите изгледаат исто, но компјутерот ги гледа како различни.", ids, rows,
                          data={"kind": "mixed_script"})

        # --- бараат проверка
        unreadable = [i for i in self.items if i["error"]]
        for i in unreadable[:500]:
            self._finding("needs_review", "warning", f"Не може да се прочита: {i['name']}", i["error"],
                          [i["drive_file_id"]], data={"kind": "unreadable"})
        shortcuts = [i for i in self.items if i["kind"] == "shortcut"]
        if shortcuts:
            self._finding("needs_review", "info", f"{plural(len(shortcuts), 'кратенка', 'кратенки')} (shortcuts)",
                          "Кратенките не се следат, за да нема двојно броење или јамки.",
                          [s["drive_file_id"] for s in shortcuts])
        old_in_active = [f for f in files if f["drive_file_id"] not in archive_ids and A.looks_archived(f["name"])]
        if old_in_active:
            self._finding("needs_review", "warning", f"{plural(len(old_in_active), 'датотека', 'датотеки')} со име што упатува на стара верзија",
                          "Изгледаат како стари или заменети верзии во активната структура.",
                          [f["drive_file_id"] for f in old_in_active])
        forms = [f for f in files if f["kind"] == "gform"]
        if forms:
            self._finding("needs_review", "info", f"Google Forms: {len(forms)}",
                          "Самите обрасци не се читаат; одговорите се читаат од поврзаниот Google Sheet (ФАЗА 3).",
                          [f["drive_file_id"] for f in forms])
        if self.depth_limited:
            self._finding("limitation", "warning", f"{plural(self.depth_limited, 'фолдер не е прочитан', 'фолдери не се прочитани')} поради длабочина",
                          "Зголемете ја поставката „Најголема длабочина на фолдери“.")

        # --- регистри и формулари
        regs = [f for f in files if f["category"] == "register"]
        forms_tpl = [f for f in files if f["category"] == "form"]
        if regs:
            self._finding("register_form", "info", f"{plural(len(regs), 'кандидат', 'кандидати')} за регистри",
                          "Режимот (EXTERNAL / MIRROR / MIGRATED) се одлучува за секој регистар во ФАЗА 3.",
                          [f["drive_file_id"] for f in regs])
        if forms_tpl:
            self._finding("register_form", "info", f"Формулари, обрасци и чек-листи: {len(forms_tpl)}",
                          "Постојните формулари се користат; нови се прават само ако нема соодветен образец.",
                          [f["drive_file_id"] for f in forms_tpl])

        # --- предлози за автоматизации (сите бараат потврда)
        dated = [f for f in files if f["profile"] and any(t.get("date_columns") for t in f["profile"].get("tabs", []))]
        if dated:
            self._finding("automation", "info", f"Годишни филтри за {plural(len(dated), 'табела', 'табели')} со колона за датум",
                          "Предлог за ФАЗА 3: читање во режим MIRROR и филтер по години. Колоните мора да се потврдат.",
                          [f["drive_file_id"] for f in dated])
        plans = [f for f in files if f["category"] == "plan"]
        if plans:
            self._finding("automation", "info", f"Планови и програми како кандидати за календарот: {len(plans)}",
                          "Предлог за ФАЗА 4. Периодичноста и роковите се внесуваат само од самиот документ, по проверка.",
                          [f["drive_file_id"] for f in plans])
        mm_linked = sum(i.get("match", {}).get("link", 0) for i in self.mapping_infos.values())
        if mm_linked:
            self._finding("automation", "info", (f"{plural(mm_linked, 'ред', 'редови')} од Master Mapping "
                           + ("има" if mm_linked % 10 == 1 and mm_linked % 100 != 11 else "имаат") + " линк до документот"),
                          "Овие редови може сигурно да се поврзат со стабилен Document ID во ФАЗА 2.")

        # --- ограничувања (секогаш)
        self._finding("limitation", "info", "Discovery само чита",
                      "Опсезите се drive.readonly и spreadsheets.readonly. Ништо во Drive не е изменето.")
        self._finding("limitation", "info", "Содржината на Word, PDF и Google Docs не се чита во ФАЗА 1",
                      "Анализата се прави по метаподатоци и називи. Читање на содржина е предвидено подоцна.")
        if self.cap_reached:
            self._finding("limitation", "critical", "Достигнат е максималниот број ставки",
                          "Не се прочитани сите датотеки. Зголемете ја поставката „Најмногу ставки за читање“.")
        if self.read_errors:
            self._finding("limitation", "warning", f"{plural(self.read_errors, 'грешка', 'грешки')} при читање",
                          "Деталите се во „Документи што бараат проверка“.")

    def _store_findings(self):
        self._beat("Подготовка на извештајот", force=True)
        findings = self.findings
        if len(findings) > MAX_FINDINGS:
            extra = len(findings) - MAX_FINDINGS
            findings = findings[:MAX_FINDINGS]
            findings.append({"category": "limitation", "severity": "warning",
                             "title": f"{extra} наоди не се зачувани", "detail": "Целосниот извештај е скратен.",
                             "file_ids": [], "row_keys": [], "data": {}})
        sql = """
            INSERT INTO discovery_findings (run_id, category, severity, title, detail, drive_file_ids,
                                            mapping_row_ids, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """
        with self.conn.transaction():
            cur = self.conn.cursor()
            cur.executemany(sql, [
                (self.run_id, f["category"], f["severity"], f["title"], f["detail"], f["file_ids"],
                 [int(x) for x in f["row_keys"]], db.jsonb(f["data"]))
                for f in findings
            ])

    def _stats(self) -> dict:
        files = self._files()
        by_kind = Counter(i["kind"] for i in self.items if i["drive_file_id"] != self.root["id"])
        by_category = Counter(f["category"] for f in files)
        sev = Counter(f["severity"] for f in self.findings)
        cat = Counter(f["category"] for f in self.findings)
        return {
            "root_name": self.root.get("name"),
            "folders": by_kind.get("folder", 0),
            "files": len(files),
            "shortcuts": by_kind.get("shortcut", 0),
            "by_kind": dict(by_kind),
            "by_category": dict(by_category),
            "max_depth": max((i["depth"] for i in self.items), default=0),
            "total_bytes": sum(f["size_bytes"] or 0 for f in files),
            "mapping": self.mapping_infos.get("ifs", {"status": "not_read"}),
            "mappings": self.mapping_infos,
            "findings_by_severity": dict(sev),
            "findings_by_category": dict(cat),
            "profiled_tables": self.profiled,
            "read_errors": self.read_errors,
            "item_cap_reached": self.cap_reached,
            "api_requests": getattr(self.client, "request_count", None),
            "service_account": getattr(self.client, "service_account_email", None),
            "duration_s": round(self.clock() - self._t0, 1),
        }

    def _finish(self):
        stats = self._stats()
        with self.conn.transaction():
            self._update_run(status="completed", finished_at=utcnow(), heartbeat_at=utcnow(),
                             master_mapping_file_id=self.mapping_file_id, stats=stats,
                             progress={"phase": "Завршено"})
            audit.log("discovery.completed", entity_type="discovery_run", entity_id=self.run_id,
                      summary=f"{stats['files']} датотеки, {stats['folders']} фолдери, "
                              f"{len(self.findings)} наоди", after={"stats": {k: stats[k] for k in (
                                  "files", "folders", "read_errors", "item_cap_reached")}},
                      actor=self.actor, conn=self.conn)

    def _fail(self, exc: Exception):
        if isinstance(exc, DiscoveryFailed):
            message = str(exc)
        else:
            log.exception("Discovery %s падна", self.run_id)
            message = f"Неочекувана грешка: {exc.__class__.__name__}: {str(exc)[:300]}"
        try:
            with self.conn.transaction():
                self._update_run(status="failed", finished_at=utcnow(), error=message,
                                 progress={"phase": "Неуспешно"})
                audit.log("discovery.failed", entity_type="discovery_run", entity_id=self.run_id,
                          summary=message[:500], actor=self.actor, conn=self.conn)
        except Exception:  # pragma: no cover
            log.exception("Не може да се запише неуспехот на Discovery %s", self.run_id)
