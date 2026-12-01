"""Подготовка при старт: миграции, каталог на модули, почетен администратор.

Се извршува еднаш во gunicorn master процесот (gunicorn.conf.py → on_starting),
пред да се стартуваат работните процеси. Работи и на Free планот на Render,
каде што нема pre-deploy команда.
"""
from __future__ import annotations

import logging

from . import audit, db, settings_store
from .catalog import sync_catalog
from .discovery.analysis import parse_drive_id
from .discovery.jobs import mark_stale_runs
from .security import hash_password, password_problems

log = logging.getLogger(__name__)


def ensure_initial_admin(conn, config: dict) -> int | None:
    if db.fetch_val("SELECT count(*) FROM users", conn=conn):
        return None
    email = (config.get("ADMIN_EMAIL") or "").strip()
    password = config.get("ADMIN_INITIAL_PASSWORD") or ""
    if not email or not password:
        log.warning("Нема корисници, а ADMIN_EMAIL / ADMIN_INITIAL_PASSWORD не се поставени. "
                    "Поставете ги на Render или користете: flask --app wsgi create-admin")
        return None
    problems = password_problems(password, email)
    if problems:
        log.warning("Почетната лозинка не ги исполнува правилата (%s). Ќе мора да се смени при првата најава.",
                    " ".join(problems))
    with conn.transaction():
        uid = db.fetch_val(
            """
            INSERT INTO users (email, full_name, password_hash, must_change_password)
            VALUES (%s, %s, %s, true) RETURNING id
            """,
            (email, config.get("ADMIN_FULL_NAME") or "Администратор", hash_password(password)),
            conn=conn,
        )
        db.execute("INSERT INTO user_roles (user_id, role_id) SELECT %s, id FROM roles WHERE code = 'administrator'",
                   (uid,), conn=conn)
        audit.log("system.bootstrap_admin", entity_type="user", entity_id=uid,
                  summary=f"Почетен администратор {email}", actor_label="систем", conn=conn)
    log.info("Создаден е почетниот администратор %s", email)
    return uid


def seed_settings(conn, config: dict) -> None:
    root = parse_drive_id(config.get("DRIVE_ROOT_FOLDER_ID"))
    if root and not settings_store.get("drive.root_folder_id", conn=conn):
        settings_store.save({"drive.root_folder_id": root}, None, conn=conn)


def bootstrap(config: dict) -> None:
    url = config["DATABASE_URL"]
    applied = db.migrate(url)
    with db.connect(url) as conn:
        sync_catalog(conn)
        if applied:
            audit.log("system.migrated", summary="Применети миграции: " + ", ".join(applied),
                      actor_label="систем", conn=conn)
        ensure_initial_admin(conn, config)
        seed_settings(conn, config)
        # Discovery без „знак на живот“ подолго од прагот се означува како прекинат.
        mark_stale_runs(conn, int(config.get("DISCOVERY_STALE_MINUTES", 10)))
    log.info("Базата е подготвена (нови миграции: %s)", ", ".join(applied) or "нема")
