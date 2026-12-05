"""Поставки што ги менува администраторот (во базата, со Audit Trail)."""
from __future__ import annotations

from . import audit, db

DEFAULTS: dict = {
    "drive.root_folder_id": "",
    "drive.master_mapping_file_id": "",
    "mapping.sheet_title": "",
    "mapping.header_row": None,
    "mapping.columns": {},
    "drive.gg_mapping_file_id": "",
    "gg_mapping.sheet_title": "",
    "gg_mapping.header_row": None,
    "gg_mapping.columns": {},
    "discovery.max_items": 20000,
    "discovery.max_depth": 30,
    "discovery.code_regex": "",
    "discovery.register_profile_limit": 100,
    "discovery.max_excel_mb": 15,
    "periods.ifs_start_month": 1,
    "periods.gg_start_month": None,          # сезона: мора да ја постави човек
    "periods.gg_season_end_month": None,
    "purchasing.purchases_register": None,
    "purchasing.receipts_register": None,
    "purchasing.suppliers_register": None,
    "purchasing.profiles_register": None,
    "purchasing.approved_statuses": None,   # опциите од паѓачкото мени „Статус“ во I3 (се читаат од Sheet)
    "lab.app_from": "2027-01-01",            # од тогаш анализите се внесуваат само во апликацијата (Ф6)
}

LABELS = {
    "work.register.purchase_order": "Регистар за налози за набавки",
    "work.register.training": "Регистар за обуки",
    "work.register.internal_audit": "Регистар за интерни ревизии",
    "drive.root_folder_id": "Коренски фолдер (Google Drive)",
    "drive.master_mapping_file_id": "Master Mapping (датотека)",
    "mapping.sheet_title": "Master Mapping — таб",
    "mapping.header_row": "Master Mapping — ред со заглавија",
    "mapping.columns": "Master Mapping — колони",
    "drive.gg_mapping_file_id": "Master Mapping GlobalG.A.P. (датотека)",
    "gg_mapping.sheet_title": "Master Mapping GlobalG.A.P. — таб",
    "gg_mapping.header_row": "Master Mapping GlobalG.A.P. — ред со заглавија",
    "gg_mapping.columns": "Master Mapping GlobalG.A.P. — колони",
    "discovery.max_items": "Најмногу ставки за читање",
    "discovery.max_depth": "Најголема длабочина на фолдери",
    "discovery.code_regex": "Шаблон за кодови на документи",
    "discovery.register_profile_limit": "Најмногу регистри за профилирање",
    "discovery.max_excel_mb": "Најголема Excel датотека за читање (MB)",
    "periods.ifs_start_month": "IFS: прв месец на годината",
    "periods.gg_start_month": "GlobalG.A.P.: прв месец на сезоната",
    "periods.gg_season_end_month": "GlobalG.A.P.: последен месец на сезоната",
    "purchasing.purchases_register": "Набавки: регистар I1",
    "purchasing.receipts_register": "Набавки: регистар I2 (прием)",
    "purchasing.suppliers_register": "Набавки: регистар I3 (оценки на добавувачи)",
    "purchasing.profiles_register": "Набавки: регистар I3 (профил на добавувачи)",
    "purchasing.approved_statuses": "Набавки: одобрени статуси (паѓачко мени во I3)",
    "lab.app_from": "Лабораторија: датум од кој анализите се внесуваат само во апликацијата",
}


def get_all(conn=None) -> dict:
    values = dict(DEFAULTS)
    for row in db.fetch_all("SELECT key, value FROM settings", conn=conn):
        values[row["key"]] = row["value"]
    return values


def get(key: str, conn=None):
    row = db.fetch_one("SELECT value FROM settings WHERE key = %s", (key,), conn=conn)
    return row["value"] if row else DEFAULTS.get(key)


def save(changes: dict, user: dict | None, conn=None) -> dict:
    """Зачувува само променетите вредности; враќа (before, after) на промените."""
    current = get_all(conn=conn)
    before = {k: current.get(k) for k, v in changes.items() if current.get(k) != v}
    after = {k: changes[k] for k in before}
    if not after:
        return {}
    with db.tx(conn):
        for key, value in after.items():
            db.execute(
                """
                INSERT INTO settings (key, value, updated_by) VALUES (%s, %s, %s)
                ON CONFLICT (key) DO UPDATE
                   SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by
                """,
                (key, db.jsonb(value), user["id"] if user else None),
                conn=conn,
            )
        audit.log("settings.changed", entity_type="settings", summary=", ".join(LABELS.get(k, k) for k in after),
                  before=before, after=after, actor=user, conn=conn)
    return after
