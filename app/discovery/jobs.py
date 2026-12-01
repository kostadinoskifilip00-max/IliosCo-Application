"""Пуштање на Discovery во позадина (нишка во веб-процесот).

Статусот и напредокот се во базата, па страницата може да се освежува.
Ако процесот се рестартира (deploy, Free план што заспива), застојаниот
Discovery се означува како „прекинат“ и може да се пушти повторно.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading

import psycopg

from .. import audit, db, settings_store
from ..google import GoogleAuthError, build_client, valid_id
from .engine import Engine

log = logging.getLogger(__name__)


class DiscoveryError(Exception):
    """Discovery не може да започне (порака за корисникот)."""


def mark_stale_runs(conn, minutes: int) -> int:
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)
    rows = db.fetch_all(
        """
        UPDATE discovery_runs
           SET status = 'interrupted', finished_at = now(),
               error = 'Прекинато: апликацијата се рестартирала или престанала да одговара. Пуштете го повторно.'
         WHERE status IN ('queued', 'running') AND coalesce(heartbeat_at, created_at) < %s
        RETURNING id
        """,
        (cutoff,),
        conn=conn,
    )
    for r in rows:
        audit.log("discovery.interrupted", entity_type="discovery_run", entity_id=r["id"],
                  summary="Застојан Discovery е означен како прекинат", actor_label="систем", conn=conn)
    return len(rows)


def start(app, user: dict) -> int:
    settings = settings_store.get_all()
    root_id = (settings.get("drive.root_folder_id") or "").strip()
    if not root_id:
        raise DiscoveryError("Прво внесете го коренскиот фолдер во Поставки.")
    if not valid_id(root_id):
        raise DiscoveryError("ID на коренскиот фолдер не е валиден. Внесете го линкот повторно во Поставки.")
    try:
        build_client(app.config)  # рана проверка дека клучот е поставен
    except GoogleAuthError as exc:
        raise DiscoveryError(str(exc)) from exc
    mark_stale_runs(db.get_conn(), app.config["DISCOVERY_STALE_MINUTES"])
    params = {k: v for k, v in settings.items() if k.startswith(("discovery.", "mapping.", "drive."))}
    try:
        with db.tx():
            run_id = db.fetch_val(
                """
                INSERT INTO discovery_runs (status, started_by, root_folder_id, params, heartbeat_at)
                VALUES ('queued', %s, %s, %s, now()) RETURNING id
                """,
                (user["id"], root_id, db.jsonb(params)),
            )
            audit.log("discovery.started", entity_type="discovery_run", entity_id=run_id,
                      summary=f"Коренски фолдер {root_id}", after={"params": params})
    except psycopg.errors.UniqueViolation as exc:
        raise DiscoveryError("Discovery веќе е во тек. Почекајте да заврши.") from exc

    actor = {"id": user["id"], "email": user["email"]}
    if app.config.get("DISCOVERY_SYNC"):
        _execute(app, run_id, settings, actor)
    else:
        t = threading.Thread(target=_execute, args=(app, run_id, settings, actor),
                             name=f"discovery-{run_id}", daemon=True)
        t.start()
    return run_id


def _execute(app, run_id: int, settings: dict, actor: dict) -> None:
    with app.app_context():
        conn = db.connect(app.config["DATABASE_URL"])
        try:
            try:
                client = build_client(app.config)
            except GoogleAuthError as exc:
                with conn.transaction():
                    db.execute("UPDATE discovery_runs SET status='failed', finished_at=now(), error=%s WHERE id=%s",
                               (str(exc), run_id), conn=conn)
                    audit.log("discovery.failed", entity_type="discovery_run", entity_id=run_id,
                              summary=str(exc), actor=actor, conn=conn)
                return
            Engine(conn, client, run_id, settings, actor=actor).run()
        except Exception:  # pragma: no cover - последна заштита
            log.exception("Discovery %s: неочекувана грешка", run_id)
        finally:
            conn.close()


def run_sync_cli(app, user: dict | None = None) -> int:
    """За командна линија / Cron Job: го извршува Discovery во истиот процес."""
    app.config["DISCOVERY_SYNC"] = True
    with app.test_request_context():
        try:
            return start(app, user or {"id": None, "email": "систем"})
        finally:
            db.close_conn()
