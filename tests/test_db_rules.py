"""Правила за интегритет вградени во базата (PostgreSQL)."""
import pytest

from app import db


def test_migrations_are_idempotent(app):
    assert db.migrate(app.config["DATABASE_URL"]) == []
    assert db.pending_migrations(app.config["DATABASE_URL"]) == []


def test_audit_log_is_append_only_and_chained(app):
    import psycopg

    url = app.config["DATABASE_URL"]
    with db.connect(url) as conn:
        for i in range(3):
            conn.execute("INSERT INTO audit_log (action, summary) VALUES (%s, %s)", ("test.action", f"ред {i}"))
        ok = conn.execute("SELECT * FROM audit_log_verify()").fetchone()
        assert ok["ok"] is True and ok["checked"] >= 3
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE audit_log SET summary = 'x' WHERE id = 1")
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM audit_log WHERE id = 1")
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("TRUNCATE audit_log")
        # Злонамерна измена со исклучен тригер (само суперкорисник) → проверката ја открива
        conn.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_change")
        conn.execute("UPDATE audit_log SET summary = 'изменето' WHERE id = 2")
        conn.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_change")
        bad = conn.execute("SELECT * FROM audit_log_verify()").fetchone()
        assert bad["ok"] is False and bad["first_bad_id"] == 2


def test_audit_occurred_at_cannot_be_backdated(app):
    with db.connect(app.config["DATABASE_URL"]) as conn:
        row = conn.execute(
            "INSERT INTO audit_log (action, occurred_at) VALUES ('test.backdate', '2001-01-01') RETURNING occurred_at"
        ).fetchone()
        assert row["occurred_at"].year >= 2026


def test_users_cannot_be_deleted(app):
    import psycopg

    with db.connect(app.config["DATABASE_URL"]) as conn, pytest.raises(psycopg.errors.RaiseException):
        conn.execute("DELETE FROM users")


def test_only_one_active_discovery(app):
    import psycopg

    with db.connect(app.config["DATABASE_URL"]) as conn:
        conn.execute("INSERT INTO discovery_runs (status, root_folder_id) VALUES ('running', 'x')")
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO discovery_runs (status, root_folder_id) VALUES ('queued', 'y')")


def test_catalog_sync_keeps_admin_changes(app):
    from app.catalog import sync_catalog

    url = app.config["DATABASE_URL"]
    with db.connect(url) as conn:
        conn.execute(
            "UPDATE role_permissions SET can_read = false WHERE module_code = 'dashboard' "
            "AND role_id = (SELECT id FROM roles WHERE code = 'operator')"
        )
        sync_catalog(conn)
        v = conn.execute(
            "SELECT can_read FROM role_permissions WHERE module_code = 'dashboard' "
            "AND role_id = (SELECT id FROM roles WHERE code = 'operator')"
        ).fetchone()
        assert v["can_read"] is False
        n = conn.execute("SELECT count(*) AS n FROM app_modules").fetchone()["n"]
        assert n == 22  # + registers_restricted (Фаза 3), + work (Фаза 10)
