"""Најава, сесии, CSRF и дозволи (точка 25).

- Лозинките се чуваат само како scrypt хаш (Werkzeug).
- Сесиите се чуваат во базата; во колачето е случаен токен, во базата
  само неговиот SHA-256 хаш. Одјавата ја поништува сесијата веднаш.
- CSRF: за најавени корисници токенот е HMAC врзан за сесијата;
  пред најава се користи „double-submit“ колаче.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
from functools import wraps
from urllib.parse import urlparse

from flask import abort, current_app, g, redirect, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import audit, db
from .catalog import ACTIONS

SESSION_COOKIE = "ilios_session"
CSRF_COOKIE = "ilios_csrf"
CSRF_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"

_dummy_hash: str | None = None


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ------------------------------------------------------------------ лозинки
def hash_password(password: str) -> str:
    return generate_password_hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return check_password_hash(password_hash, password)
    except (ValueError, TypeError):
        return False


def _burn_time(password: str) -> None:
    """Иста работа како при вистинска проверка, за да не се открива дали е-поштата постои."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = generate_password_hash(secrets.token_urlsafe(16))
    check_password_hash(_dummy_hash, password or "")


def password_problems(password: str, email: str | None = None) -> list[str]:
    problems = []
    if len(password) < 10:
        problems.append("Лозинката мора да има најмалку 10 знаци.")
    if len(password) > 200:
        problems.append("Лозинката е предолга (најмногу 200 знаци).")
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        problems.append("Лозинката мора да содржи и букви и бројки.")
    if email:
        local = email.split("@")[0].lower()
        if len(local) >= 3 and local in password.lower():
            problems.append("Лозинката не смее да го содржи името од е-поштата.")
    return problems


# ------------------------------------------------------------------ сесии
def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _client_meta():
    return (request.remote_addr or None), ((request.user_agent.string or "")[:300] or None)


def start_session(user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    expires = utcnow() + dt.timedelta(hours=current_app.config["SESSION_HOURS"])
    ip, ua = _client_meta()
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at, ip, user_agent) VALUES (%s, %s, %s, %s, %s)",
        (_token_hash(token), user_id, expires, ip, ua),
    )
    g.new_session_token = token


def end_session() -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.execute(
            "UPDATE sessions SET revoked_at = now() WHERE token_hash = %s AND revoked_at IS NULL",
            (_token_hash(token),),
        )
    g.clear_session_cookie = True


def revoke_user_sessions(user_id: int, except_current: bool = False) -> None:
    current = request.cookies.get(SESSION_COOKIE) if except_current else None
    if current:
        db.execute(
            "UPDATE sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL AND token_hash <> %s",
            (user_id, _token_hash(current)),
        )
    else:
        db.execute("UPDATE sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL", (user_id,))


def load_current_user() -> None:
    g.user = None
    g.session_token_hash = None
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return
    idle_cutoff = utcnow() - dt.timedelta(minutes=current_app.config["SESSION_IDLE_MINUTES"])
    th = _token_hash(token)
    row = db.fetch_one(
        """
        SELECT s.id AS session_id, s.last_seen_at,
               u.id, u.email, u.full_name, u.must_change_password, u.department, u.job_title
          FROM sessions s
          JOIN users u ON u.id = s.user_id
         WHERE s.token_hash = %s
           AND s.revoked_at IS NULL
           AND s.expires_at > now()
           AND s.last_seen_at > %s
           AND u.is_active
        """,
        (th, idle_cutoff),
    )
    if not row:
        g.clear_session_cookie = True
        return
    if utcnow() - row["last_seen_at"] > dt.timedelta(seconds=60):
        db.execute("UPDATE sessions SET last_seen_at = now() WHERE id = %s", (row["session_id"],))
    g.user = {k: row[k] for k in ("id", "email", "full_name", "must_change_password", "department", "job_title")}
    g.session_token_hash = th


def authenticate(email: str, password: str):
    """Враќа (корисник, None) или (None, порака за грешка)."""
    generic = "Погрешна е-пошта или лозинка."
    email_n = (email or "").strip().lower()
    if not email_n or not password:
        return None, "Внесете е-пошта и лозинка."
    user = db.fetch_one("SELECT * FROM users WHERE lower(email) = %s", (email_n,))
    if not user:
        _burn_time(password)
        audit.log("auth.login_failed", entity_type="user", summary="Обид со непостоечка е-пошта",
                  actor_label=email_n[:120])
        return None, generic
    now = utcnow()
    if user["locked_until"] and user["locked_until"] > now:
        from .timefmt import fmt_datetime

        return None, (
            "Сметката е привремено заклучена поради повеќе неуспешни обиди. "
            f"Обидете се повторно по {fmt_datetime(user['locked_until'], seconds=False)}."
        )
    if not user["is_active"]:
        _burn_time(password)
        audit.log("auth.login_failed", entity_type="user", entity_id=user["id"],
                  summary="Обид за најава на деактивирана сметка", actor_label=email_n)
        return None, generic
    if not verify_password(user["password_hash"], password):
        failures = user["failed_logins"] + 1
        max_f = current_app.config["LOGIN_MAX_FAILURES"]
        locked_until = None
        if failures >= max_f:
            locked_until = now + dt.timedelta(minutes=current_app.config["LOGIN_LOCK_MINUTES"])
            failures = 0
        with db.tx():
            db.execute("UPDATE users SET failed_logins = %s, locked_until = %s WHERE id = %s",
                       (failures, locked_until, user["id"]))
            audit.log("auth.login_failed", entity_type="user", entity_id=user["id"],
                      summary="Погрешна лозинка", actor_label=email_n)
            if locked_until:
                audit.log("auth.locked", entity_type="user", entity_id=user["id"],
                          summary=f"Заклучена по {max_f} неуспешни обиди", actor_label=email_n)
        if locked_until:
            return None, ("Сметката е привремено заклучена поради повеќе неуспешни обиди. "
                          f"Обидете се повторно за {current_app.config['LOGIN_LOCK_MINUTES']} минути.")
        return None, generic
    with db.tx():
        db.execute(
            "UPDATE users SET failed_logins = 0, locked_until = NULL, last_login_at = now() WHERE id = %s",
            (user["id"],),
        )
        start_session(user["id"])
        audit.log("auth.login", entity_type="user", entity_id=user["id"], actor=user)
    return user, None


# ------------------------------------------------------------------ CSRF
def csrf_token() -> str:
    th = getattr(g, "session_token_hash", None)
    if getattr(g, "user", None) and th:
        key = current_app.config["SECRET_KEY"].encode("utf-8")
        return hmac.new(key, b"csrf:" + th, hashlib.sha256).hexdigest()
    tok = getattr(g, "anon_csrf", None)
    if tok:
        return tok
    tok = request.cookies.get(CSRF_COOKIE)
    if not tok or len(tok) < 20:
        tok = secrets.token_urlsafe(32)
        g.set_csrf_cookie = True
    g.anon_csrf = tok
    return tok


class CSRFError(Exception):
    pass


def check_csrf() -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    origin = request.headers.get("Origin")
    if origin and origin != "null" and urlparse(origin).netloc != request.host:
        raise CSRFError("Барањето доаѓа од друга страница.")
    sent = request.form.get(CSRF_FIELD) or request.headers.get(CSRF_HEADER) or ""
    if getattr(g, "user", None) and getattr(g, "session_token_hash", None):
        expected = csrf_token()
    else:
        expected = request.cookies.get(CSRF_COOKIE) or ""
    if not sent or not expected or not secrets.compare_digest(sent, expected):
        raise CSRFError("Неважечки безбедносен токен на формуларот.")


def cookie_secure() -> bool:
    mode = current_app.config.get("COOKIE_SECURE", "auto")
    if mode == "true":
        return True
    if mode == "false":
        return False
    return request.is_secure


def apply_cookies(response):
    secure = cookie_secure()
    if getattr(g, "clear_session_cookie", False) and not getattr(g, "new_session_token", None):
        response.delete_cookie(SESSION_COOKIE, path="/", secure=secure, httponly=True, samesite="Lax")
    if getattr(g, "new_session_token", None):
        response.set_cookie(
            SESSION_COOKIE, g.new_session_token, max_age=current_app.config["SESSION_HOURS"] * 3600,
            path="/", secure=secure, httponly=True, samesite="Lax",
        )
    if getattr(g, "set_csrf_cookie", False):
        response.set_cookie(CSRF_COOKIE, g.anon_csrf, path="/", secure=secure, httponly=True, samesite="Lax")
    return response


# ------------------------------------------------------------------ дозволи
def load_permissions(user_id: int) -> dict[str, set[str]]:
    roles = db.fetch_all(
        "SELECT r.code FROM user_roles ur JOIN roles r ON r.id = ur.role_id WHERE ur.user_id = %s",
        (user_id,),
    )
    codes = {r["code"] for r in roles}
    from .catalog import MODULES

    if "administrator" in codes:
        # Администраторот секогаш има сè, за да не може да се заклучи системот.
        return {m.code: set(ACTIONS) for m in MODULES}
    rows = db.fetch_all(
        """
        SELECT rp.module_code,
               bool_or(rp.can_read) AS can_read, bool_or(rp.can_create) AS can_create,
               bool_or(rp.can_edit) AS can_edit, bool_or(rp.can_approve) AS can_approve,
               bool_or(rp.can_archive) AS can_archive
          FROM user_roles ur
          JOIN role_permissions rp ON rp.role_id = ur.role_id
         WHERE ur.user_id = %s
         GROUP BY rp.module_code
        """,
        (user_id,),
    )
    perms: dict[str, set[str]] = {}
    for r in rows:
        perms[r["module_code"]] = {a for a in ACTIONS if r[f"can_{a}"]}
    return perms


def permissions() -> dict[str, set[str]]:
    if getattr(g, "user", None) is None:
        return {}
    if not hasattr(g, "_perms"):
        g._perms = load_permissions(g.user["id"])
    return g._perms


def can(module: str, action: str = "read") -> bool:
    return action in permissions().get(module, set())


def user_role_codes(user_id: int) -> list[str]:
    return [r["code"] for r in db.fetch_all(
        "SELECT r.code FROM user_roles ur JOIN roles r ON r.id = ur.role_id WHERE ur.user_id = %s ORDER BY r.sort_order",
        (user_id,),
    )]


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            nxt = request.full_path if request.method == "GET" else None
            return redirect(url_for("auth.login", next=nxt.rstrip("?") if nxt else None))
        if g.user["must_change_password"] and request.endpoint not in ("auth.change_password", "auth.logout"):
            return redirect(url_for("auth.change_password"))
        return view(*args, **kwargs)

    return wrapped


def require(module: str, action: str = "read"):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not can(module, action):
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def safe_next(target: str | None) -> str | None:
    """Пренасочување само кон страници од истата апликација."""
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/") or target.startswith("//"):
        return None
    return target
