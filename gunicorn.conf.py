"""Gunicorn поставки за Render."""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = 120
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info").lower()
forwarded_allow_ips = "*"  # Render е единствениот пристап до процесот


def on_starting(server):
    """Еднаш, пред работните процеси: миграции, модули, почетен администратор."""
    from app.bootstrap import bootstrap
    from app.config import load_config

    bootstrap(load_config())
