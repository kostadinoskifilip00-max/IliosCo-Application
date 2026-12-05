"""ILIOS стандарди — веб-апликација (ФАЗА 1: Discovery и архитектура)."""
from __future__ import annotations

import logging
import uuid

from flask import Flask, flash, g, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db, security, timefmt
from .catalog import GROUPS, MODULES
from .config import load_config

_PUBLIC_ENDPOINTS = {"static", "health.healthz", "api.health"}


def create_app(overrides: dict | None = None) -> Flask:
    config = load_config()
    if overrides:
        config.update(overrides)
    app = Flask(__name__)
    app.config.update(config)
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # Render е пред апликацијата
    logging.basicConfig(level=config["LOG_LEVEL"], format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    timefmt.set_timezone(config["APP_TIMEZONE"])

    from .views import (
        activities,
        admin,
        api,
        auth,
        dashboard,
        documents,
        health,
        integration,
        modules,
        purchasing,
        registers,
    )

    for bp in (auth.bp, dashboard.bp, integration.bp, documents.bp, registers.bp, activities.bp, admin.bp, modules.bp, api.bp, health.bp, purchasing.bp):
        app.register_blueprint(bp)
    from .views import laboratory  # ФАЗА 6

    app.register_blueprint(laboratory.bp)

    from .views import audits as audits_views  # ФАЗА 7
    app.register_blueprint(audits_views.bp)
    from .views import globalgap  # ФАЗА 9

    app.register_blueprint(globalgap.bp)
    from .views import kpi as kpi_views  # ФАЗА 8
    app.register_blueprint(kpi_views.bp)
    from .views import work as work_views  # ФАЗА 10
    app.register_blueprint(work_views.bp)

    # Поголемо ограничување само за прикачувањето докази кај „+ Задача“ (обука, ревизија): извештаи,
    # листи на присутни, сертификати. Мора да се постави пред проверката на CSRF, која ја чита формата.
    upload_endpoints = {"work.new_item", "work.add_files"}

    @app.before_request
    def _before():
        if request.endpoint in upload_endpoints:
            request.max_content_length = 40 * 1024 * 1024
        g.request_id = uuid.uuid4().hex[:16]
        g.user = None
        if request.endpoint in _PUBLIC_ENDPOINTS:
            return None
        security.load_current_user()
        try:
            security.check_csrf()
        except security.CSRFError as exc:
            if g.user is None:
                flash("Сесијата истече. Најавете се повторно.", "warning")
                return redirect(url_for("auth.login"))
            flash(f"{exc} Освежете ја страницата и обидете се повторно.", "error")
            return redirect(request.referrer if security.safe_next(_path_of(request.referrer)) else url_for(
                "dashboard.index"))
        return None

    @app.after_request
    def _after(response):
        security.apply_cookies(response) if request.endpoint not in _PUBLIC_ENDPOINTS else None
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if request.is_secure:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.endpoint != "static":
            h.setdefault("Cache-Control", "no-store")
        return response

    app.teardown_appcontext(db.close_conn)

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException):
        if request.path.startswith("/api/"):
            return jsonify({"error": exc.name, "message": exc.description}), exc.code
        if exc.code in (403, 404):
            return render_template(f"errors/{exc.code}.html"), exc.code
        return render_template("errors/generic.html", code=exc.code, message=exc.description), exc.code

    @app.errorhandler(Exception)
    def _server_error(exc: Exception):
        if isinstance(exc, HTTPException):
            return _http_error(exc)
        app.logger.exception("Неочекувана грешка (барање %s)", getattr(g, "request_id", "?"))
        if request.path.startswith("/api/"):
            return jsonify({"error": "server_error", "request_id": getattr(g, "request_id", None)}), 500
        return render_template("errors/500.html", request_id=getattr(g, "request_id", None)), 500

    @app.context_processor
    def _ctx():
        def nav():
            if g.get("user") is None:
                return []
            groups = []
            for key, label in GROUPS.items():
                mods = [m for m in MODULES if m.group == key and security.can(m.code, "read")]
                if mods:
                    groups.append((label, mods))
            return groups

        return {"nav": nav, "app_version": app.config["APP_VERSION"]}

    # Глобални функции се достапни и во увезените макроа (macros.html).
    app.add_template_global(security.csrf_token, "csrf_token")
    app.add_template_global(security.can, "can")

    app.add_template_filter(timefmt.fmt_datetime, "dt")
    app.add_template_filter(timefmt.fmt_date, "d")
    app.add_template_filter(timefmt.fmt_int, "n")
    app.add_template_filter(timefmt.fmt_bytes, "bytes")
    from .registers import ref as _rowref
    app.add_template_filter(_rowref, "rowref")
    app.add_template_global(timefmt.fmt_pct, "pct")
    app.add_template_global(timefmt.fmt_duration, "duration")

    from .cli import register as register_cli

    register_cli(app)
    return app


def _path_of(url: str | None) -> str | None:
    if not url:
        return None
    from urllib.parse import urlparse

    p = urlparse(url)
    if p.netloc and p.netloc != request.host:
        return None
    return p.path or "/"
