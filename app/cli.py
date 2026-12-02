"""Команди: flask --app wsgi <команда>."""
from __future__ import annotations

import getpass

import click

from . import audit, db
from .bootstrap import bootstrap
from .security import hash_password, password_problems


def register(app):
    @app.cli.command("migrate")
    def migrate_cmd():
        """Миграции + каталог на модули + почетен администратор."""
        bootstrap(app.config)
        click.echo("Базата е подготвена.")

    @app.cli.command("create-admin")
    @click.option("--email", prompt="Е-пошта")
    @click.option("--name", "full_name", prompt="Име и презиме")
    def create_admin(email, full_name):
        """Создава администратор (кога нема пристап до апликацијата)."""
        password = getpass.getpass("Лозинка: ")
        problems = password_problems(password, email)
        if problems:
            raise click.ClickException(" ".join(problems))
        with db.connect(app.config["DATABASE_URL"]) as conn, conn.transaction():
            uid = db.fetch_val(
                "INSERT INTO users (email, full_name, password_hash, must_change_password) "
                "VALUES (%s, %s, %s, false) RETURNING id",
                (email.strip(), full_name.strip(), hash_password(password)), conn=conn)
            db.execute("INSERT INTO user_roles (user_id, role_id) SELECT %s, id FROM roles "
                       "WHERE code = 'administrator'", (uid,), conn=conn)
            audit.log("user.created", entity_type="user", entity_id=uid, summary=f"{email} (командна линија)",
                      actor_label="командна линија", conn=conn)
        click.echo(f"Создаден администратор #{uid}.")

    @app.cli.command("discover")
    def discover_cmd():
        """Го извршува Discovery во овој процес (на пр. Render Cron Job)."""
        from .discovery.jobs import run_sync_cli

        run_id = run_sync_cli(app)
        with db.connect(app.config["DATABASE_URL"]) as conn:
            row = db.fetch_one("SELECT status, error FROM discovery_runs WHERE id = %s", (run_id,), conn=conn)
        click.echo(f"Discovery #{run_id}: {row['status']} {row['error'] or ''}")

    @app.cli.command("reconcile")
    def reconcile_cmd():
        """Ги споредува документите во сила со Drive (на пр. Render Cron Job)."""
        from . import reconcile
        from .google import build_client

        c = reconcile.run(None, build_client(app.config), limit=None, budget_s=None)
        click.echo(" ".join(f"{k}={v}" for k, v in c.items()))

    @app.cli.command("sync-registers")
    def sync_registers_cmd():
        """Ги чита сите регистри во режим „синхронизација“ од Drive (на пр. Render Cron Job)."""
        from . import registers
        from .google import build_client

        c = registers.sync(None, build_client(app.config), limit=None, budget_s=None)
        click.echo(" ".join(f"{k}={v}" for k, v in c.items() if k != "messages"))
        for m in dict.fromkeys(c["messages"]):
            click.echo(f"  ! {m}")

    @app.cli.command("seed-registers")
    def seed_registers_cmd():
        """Почетен каталог на регистри од предлогот за Фаза 3 (повторно пуштање не дуплира)."""
        from . import registers

        for r in registers.seed(None):
            click.echo(f"{r['name']}: {r['result']}"
                       + (f" | датум: {r['date_column']}" if r.get("date_column") else "")
                       + (f" | извори: {r['sources']}" if "sources" in r else "")
                       + (f" | {'; '.join(r['notes'])}" if r.get("notes") else ""))

    @app.cli.command("seed-gg")
    def seed_gg_cmd():
        """ФАЗА 9: GG регистрите (G6 табови, листа на препарати, P&Cs) во каталогот на регистри."""
        from . import gg, registers

        for r in registers.seed(None, gg.SEED):
            click.echo(f"{r['name']}: {r['result']}" + (f" | {'; '.join(r['notes'])}" if r.get("notes") else ""))

    @app.cli.command("verify-audit")
    def verify_audit_cmd():
        """Проверка на интегритетот на Audit Trail."""
        with db.connect(app.config["DATABASE_URL"]) as conn:
            r = audit.verify(conn=conn)
        click.echo(f"{'OK' if r['ok'] else 'ПРОБЛЕМ'}: {r['checked']} записи. {r['message']} {r['last_hash'] or ''}")
        if not r["ok"]:
            raise SystemExit(1)

    @app.cli.command("plan-activities")
    def plan_activities_cmd():
        """Создава задачи од потврдените активности до крајот на периодот (на пр. дневен Render Cron Job)."""
        from . import activities

        click.echo(f"Нови задачи: {activities.plan(None)}")

    @app.cli.command("send-digests")
    def send_digests_cmd():
        """Дневен преглед на задачите по е-пошта (еднаш дневно; без SMTP поставки — исклучено)."""
        from . import mail

        res = mail.send_digests()
        click.echo(f"Испратени: {res['sent']}, неуспешни: {res['failed']}" + (f" ({res['skipped']})" if res["skipped"] else ""))
        if res["failed"]:
            raise SystemExit(1)
