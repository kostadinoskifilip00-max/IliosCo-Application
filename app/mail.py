"""Известувања по е-пошта преку Gmail (службена сметка на iliosco.mk), само стандардна библиотека.

Без SMTP_USER, SMTP_PASSWORD (App Password) и MAIL_FROM е-поштата е исклучена и апликацијата тоа го кажува.
Секое праќање и секоја грешка се во Audit Trail (без лозинката).
"""
from __future__ import annotations

import datetime as dt
import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app

from . import audit, db, timefmt
from .activities import NOTIFY_DAYS
from .doccontrol import DocError

MISSING_MSG = ("Е-поштата е исклучена: не се поставени SMTP_USER, SMTP_PASSWORD (App Password од Google) и "
               "MAIL_FROM во околината на Render.")


def missing() -> list[str]:
    c = current_app.config
    return [k for k in ("SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM") if not c.get(k)]


def send(to: str, subject: str, body: str) -> None:
    if missing():
        raise DocError(MISSING_MSG)
    c = current_app.config
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = c["MAIL_FROM"], to, subject
    msg.set_content(body)
    with smtplib.SMTP(c["SMTP_HOST"], c["SMTP_PORT"], timeout=20) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(c["SMTP_USER"], c["SMTP_PASSWORD"])
        s.send_message(msg)


def send_test(user) -> None:
    try:
        send(user["email"], "ILIOS стандарди: пробна порака", "Е-поштата од апликацијата ILIOS стандарди работи.")
    except (smtplib.SMTPException, OSError) as exc:
        with db.tx():
            audit.log("mail.failed", entity_type="user", entity_id=user["id"],
                      summary=f"Пробна порака до {user['email']}: {exc.__class__.__name__}")
        raise DocError(f"Пораката не е испратена ({exc.__class__.__name__}: {exc}).") from exc
    with db.tx():
        audit.log("mail.sent", entity_type="user", entity_id=user["id"], summary=f"Пробна порака до {user['email']}")


def _digest(user_id: int, today: dt.date) -> list[dict]:
    rows = db.fetch_all(
        """SELECT t.due_on, d.title, d.code FROM activity_tasks t JOIN activity_definitions d ON d.id = t.definition_id
            WHERE t.status = 'open' AND d.responsible_user_id = %s AND t.due_on <= %s ORDER BY t.due_on, d.title""",
        (user_id, today + dt.timedelta(days=NOTIFY_DAYS)))
    # ФАЗА 10: и налозите и задачите од „+ Задача“ (итните секогаш, другите со рок во следните 7 дена).
    from .work import digest_rows

    rows += [{"due_on": r["due_on"], "code": r["code"],
              "title": r["title"] + (" (За веднаш)" if r["urgency"] == "urgent" else "")}
             for r in digest_rows(user_id, today)]
    return sorted(rows, key=lambda r: (r["due_on"], r["title"]))


def send_digests(today: dt.date | None = None) -> dict:
    """Дневен преглед (задоцнети + рок за 7 дена) до секој одговорен, најмногу еднаш дневно по корисник.
    Се праќа надвор од трансакција: SMTP не смее да го држи заклучувањето на Audit Trail."""
    today = today or timefmt.today()
    res = {"sent": 0, "failed": 0, "skipped": None}
    if missing():
        res["skipped"] = MISSING_MSG
        return res
    # Сесиско (не трансакциско) заклучување: два процеси не праќаат истовремено.
    if not db.fetch_val("SELECT pg_try_advisory_lock(hashtext('mail.digest'))"):
        res["skipped"] = "Друг процес го праќа прегледот."
        return res
    try:
        _send_all(today, res)
    finally:
        db.fetch_val("SELECT pg_advisory_unlock(hashtext('mail.digest'))")
    _save_last(res)
    return res


def _save_last(res: dict) -> None:
    last = {**res, "at": timefmt.local(dt.datetime.now(dt.UTC)).strftime("%d.%m.%Y %H:%M")}
    with db.tx():
        db.execute("""INSERT INTO settings (key, value) VALUES ('mail.digest_last', %s)
                      ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (db.jsonb(last),))


def _send_all(today: dt.date, res: dict) -> None:
    done = {r["user_id"] for r in db.fetch_all("SELECT user_id FROM mail_digest_log WHERE sent_on = %s", (today,))}
    already = 0
    for u in db.fetch_all("SELECT id, email, full_name FROM users WHERE is_active ORDER BY id"):
        rows = _digest(u["id"], today)
        if not rows:
            continue
        if u["id"] in done:
            already += 1
            continue
        late = sum(r["due_on"] < today for r in rows)
        body = "\n".join([f"Почитувани {u['full_name']},", "",
                          f"Задоцнети задачи: {late}; со рок во следните {NOTIFY_DAYS} дена: {len(rows) - late}.", ""]
                         + [f"- {timefmt.fmt_date(r['due_on'])}{' (задоцнета)' if r['due_on'] < today else ''}: "
                            f"{(r['code'] + ' ') if r['code'] else ''}{r['title']}" for r in rows]
                         + ["", "ILIOS стандарди"])
        try:
            send(u["email"], f"ILIOS стандарди: {len(rows)} задачи ({late} задоцнети)", body)
        except (smtplib.SMTPException, OSError) as exc:
            res["failed"] += 1        # без ознака: следното пуштање истиот ден повторно се обидува
            with db.tx():
                audit.log("mail.failed", entity_type="user", entity_id=u["id"],
                          summary=f"Дневен преглед до {u['email']}: {exc.__class__.__name__}")
            continue
        res["sent"] += 1
        with db.tx():
            db.execute("INSERT INTO mail_digest_log (user_id, sent_on) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                       (u["id"], today))
            audit.log("mail.sent", entity_type="user", entity_id=u["id"],
                      summary=f"Дневен преглед до {u['email']}: {len(rows)} задачи")
    if already and not res["sent"] and not res["failed"]:
        res["skipped"] = "Дневниот преглед е веќе испратен денес."
