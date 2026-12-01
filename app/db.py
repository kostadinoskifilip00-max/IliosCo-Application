"""Пристап до PostgreSQL (psycopg 3) и миграции на шемата.

Секое HTTP барање добива сопствена врска (autocommit). Повеќе измени што
мора да успеат или да паднат заедно се пишуваат во `with tx():` блок —
вклучително и записот во Audit Trail.
"""
from __future__ import annotations

import datetime as dt
import decimal
import hashlib
import logging
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
MIGRATION_LOCK_KEY = 7_274_671  # произволен клуч за pg_advisory_lock


def connect(url: str, autocommit: bool = True):
    return psycopg.connect(url, autocommit=autocommit, row_factory=dict_row)


# ---------------------------------------------------------------- врска по барање
def get_conn():
    from flask import current_app, g

    if "db_conn" not in g:
        g.db_conn = connect(current_app.config["DATABASE_URL"])
    return g.db_conn


def close_conn(_exc=None):
    from flask import g

    conn = g.pop("db_conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:  # pragma: no cover - затворање при грешка
            log.exception("Грешка при затворање на врската со базата")


def fetch_all(sql: str, params=None, conn=None) -> list[dict]:
    return (conn or get_conn()).execute(sql, params).fetchall()


def fetch_one(sql: str, params=None, conn=None) -> dict | None:
    return (conn or get_conn()).execute(sql, params).fetchone()


def fetch_val(sql: str, params=None, conn=None):
    row = fetch_one(sql, params, conn)
    if not row:
        return None
    return next(iter(row.values()))


def execute(sql: str, params=None, conn=None) -> int:
    return (conn or get_conn()).execute(sql, params).rowcount


def tx(conn=None):
    """Трансакција: `with tx(): ...` — сè или ништо."""
    return (conn or get_conn()).transaction()


def to_jsonable(value):
    """Претвора вредности во облик што може да се зачува како JSON."""
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def jsonb(value):
    return Jsonb(to_jsonable(value))


# ---------------------------------------------------------------- миграции
def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def migrate(url: str) -> list[str]:
    """Ги применува новите SQL миграции по ред. Безбедно е за повеќе процеси:
    pg_advisory_lock обезбедува само еден процес да мигрира во исто време."""
    applied_now: list[str] = []
    with connect(url) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_KEY,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version    text PRIMARY KEY,
                    checksum   text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            applied = {
                r["version"]: r["checksum"]
                for r in conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
            }
            for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
                version = path.stem
                text = path.read_text(encoding="utf-8")
                checksum = _checksum(text)
                if version in applied:
                    if applied[version] != checksum:
                        raise RuntimeError(
                            f"Миграцијата {version} е изменета откако е применета. "
                            "Применетите миграции не смеат да се менуваат — додадете нова."
                        )
                    continue
                log.info("Применувам миграција %s", version)
                with conn.transaction():
                    conn.execute(text)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                        (version, checksum),
                    )
                applied_now.append(version)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_KEY,))
    return applied_now


def pending_migrations(url: str) -> list[str]:
    files = [p.stem for p in sorted(MIGRATIONS_DIR.glob("*.sql"))]
    with connect(url) as conn:
        exists = conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL AS ok").fetchone()["ok"]
        if not exists:
            return files
        done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    return [f for f in files if f not in done]
