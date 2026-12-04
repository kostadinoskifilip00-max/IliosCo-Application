"""Конфигурација од променливи на околина (environment variables).

Сите тајни (лозинки, клучеви) доаѓаат од Render, никогаш од кодот.
"""
from __future__ import annotations

import logging
import os
import secrets

log = logging.getLogger(__name__)

APP_VERSION = "0.2.0-faza2"


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "da", "on")


def load_config(env: dict | None = None) -> dict:
    env = dict(os.environ if env is None else env)
    app_env = env.get("APP_ENV", "production").strip().lower()

    secret_key = env.get("SECRET_KEY", "").strip()
    if not secret_key:
        if app_env == "production":
            raise RuntimeError(
                "SECRET_KEY не е поставен. На Render се генерира автоматски од render.yaml "
                "(generateValue: true); локално поставете го во околината."
            )
        secret_key = secrets.token_urlsafe(48)
        log.warning("SECRET_KEY не е поставен — генериран е привремен клуч (само за развој).")

    database_url = env.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL не е поставен. На Render се поврзува од базата преку render.yaml "
            "(fromDatabase → connectionString)."
        )

    cookie_secure = env.get("COOKIE_SECURE", "auto").strip().lower()

    return {
        "APP_ENV": app_env,
        "APP_VERSION": APP_VERSION,
        "SECRET_KEY": secret_key,
        "DATABASE_URL": database_url,
        "APP_TIMEZONE": env.get("APP_TIMEZONE", "Europe/Skopje"),
        # Почетен администратор (се користи само ако во базата нема корисници)
        "ADMIN_EMAIL": env.get("ADMIN_EMAIL", "").strip(),
        "ADMIN_FULL_NAME": env.get("ADMIN_FULL_NAME", "Администратор").strip(),
        "ADMIN_INITIAL_PASSWORD": env.get("ADMIN_INITIAL_PASSWORD", ""),
        # Google service account: Secret File на Render или JSON во променлива
        "GOOGLE_SERVICE_ACCOUNT_FILE": env.get(
            "GOOGLE_SERVICE_ACCOUNT_FILE", "/etc/secrets/google-service-account.json"
        ),
        "GOOGLE_SERVICE_ACCOUNT_JSON": env.get("GOOGLE_SERVICE_ACCOUNT_JSON", ""),
        # Почетна вредност за коренскиот фолдер (може да се смени во Поставки)
        "DRIVE_ROOT_FOLDER_ID": env.get("DRIVE_ROOT_FOLDER_ID", "").strip(),
        # Сесии
        "SESSION_HOURS": int(env.get("SESSION_HOURS", "12")),
        "SESSION_IDLE_MINUTES": int(env.get("SESSION_IDLE_MINUTES", "120")),
        "COOKIE_SECURE": cookie_secure,  # auto | true | false
        # Заштита од погодување лозинка
        "LOGIN_MAX_FAILURES": int(env.get("LOGIN_MAX_FAILURES", "5")),
        "LOGIN_LOCK_MINUTES": int(env.get("LOGIN_LOCK_MINUTES", "15")),
        # Discovery
        "DISCOVERY_SYNC": _bool(env.get("DISCOVERY_SYNC"), False),
        "DISCOVERY_STALE_MINUTES": int(env.get("DISCOVERY_STALE_MINUTES", "10")),
        "LOG_LEVEL": env.get("LOG_LEVEL", "INFO").upper(),
        # Е-пошта: Gmail на iliosco.mk со App Password. Без нив е-поштата е исклучена (app/mail.py).
        "SMTP_HOST": env.get("SMTP_HOST", "smtp.gmail.com").strip(),
        "SMTP_PORT": int(env.get("SMTP_PORT", "587")),
        "SMTP_USER": env.get("SMTP_USER", "").strip(),
        "SMTP_PASSWORD": env.get("SMTP_PASSWORD", ""),
        "MAIL_FROM": env.get("MAIL_FROM", "").strip(),
    }
