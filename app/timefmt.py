"""Форматирање на датуми, броеви и големини за македонскиот интерфејс."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

_TZ_NAME = "Europe/Skopje"


def set_timezone(name: str) -> None:
    global _TZ_NAME
    _TZ_NAME = name


def local(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(ZoneInfo(_TZ_NAME))


def today() -> dt.date:
    """Денешниот датум во временската зона на апликацијата (серверите на Render се во UTC)."""
    return dt.datetime.now(ZoneInfo(_TZ_NAME)).date()


def fmt_datetime(value, seconds: bool = False) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, dt.datetime):
        v = local(value)
        return v.strftime("%d.%m.%Y %H:%M:%S" if seconds else "%d.%m.%Y %H:%M")
    if isinstance(value, dt.date):
        return value.strftime("%d.%m.%Y")
    return str(value)


def fmt_date(value) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, dt.datetime):
        return local(value).strftime("%d.%m.%Y")
    if isinstance(value, dt.date):
        return value.strftime("%d.%m.%Y")
    return str(value)


def fmt_int(value) -> str:
    if value is None:
        return "—"
    try:
        return f"{int(value):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(value)


def fmt_pct(part, whole) -> str:
    if not whole:
        return "—"
    return f"{100.0 * part / whole:.0f}%"


def fmt_bytes(value) -> str:
    if value is None:
        return "—"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}".replace(".", ",")
        size /= 1024
    return str(value)


def fmt_duration(start, end) -> str:
    if not start or not end:
        return "—"
    secs = int((end - start).total_seconds())
    if secs < 60:
        return f"{secs} с"
    mins, secs = divmod(secs, 60)
    if mins < 60:
        return f"{mins} мин {secs} с"
    hours, mins = divmod(mins, 60)
    return f"{hours} ч {mins} мин"
