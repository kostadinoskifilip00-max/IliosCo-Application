"""ФАЗА 4: календар, дефиниции на активности, центар за задачи."""
from __future__ import annotations

import datetime as dt
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import activities as Act
from .. import db, security, timefmt
from .. import doccontrol as D
from ..google import GoogleAuthError
from .documents import _client

bp = Blueprint("activities", __name__)


def daily_plan() -> None:
    """Дневното продолжување на задачите; грешка (на пр. непоставена GG сезона) се прикажува, не се крие."""
    try:
        Act.ensure_planned()
    except D.DocError as exc:
        from .. import mail
        state = "исклучена (нема SMTP поставки)" if mail.missing() else "дневниот преглед се праќа во позадина"
        flash(f"Задачите не се продолжија автоматски: {exc} Е-пошта: {state}.", "error")
VIEWS = {"day": "Ден", "week": "Недела", "month": "Месец", "year": "Година"}


@bp.app_template_global("my_alerts")
def my_alerts():
    """Известувања за најавениот корисник (број во заглавјето)."""
    if not getattr(g, "user", None) or not security.can("tasks"):
        return None
    return Act.alerts(g.user["id"])


@bp.app_template_global("activities_dashboard")
def activities_dashboard():
    if not (security.can("calendar") or security.can("tasks")):
        return None
    return Act.dashboard(security.can("registers_restricted"))


def _range(view: str, day: dt.date) -> tuple[dt.date, dt.date]:
    if view == "day":
        return day, day
    if view == "week":
        start = day - dt.timedelta(days=day.weekday())
        return start, start + dt.timedelta(days=6)
    if view == "year":
        return dt.date(day.year, 1, 1), dt.date(day.year, 12, 31)
    start = day.replace(day=1)
    return start, (start + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)


@bp.route("/calendar/")
@security.require("calendar")
def calendar_view():
    daily_plan()
    view = request.args.get("view") if request.args.get("view") in VIEWS else "month"
    try:
        day = dt.date.fromisoformat(request.args.get("date") or "")
    except ValueError:
        day = timefmt.today()
    std = request.args.get("standard") if request.args.get("standard") in Act.STANDARDS else None
    start, end = _range(view, day)
    rows = Act.tasks_between(start, end, standard=std)
    by_day: dict[dt.date, list] = {}
    for t in rows:
        by_day.setdefault(t["due_on"], []).append(t)
    step = {"day": 1, "week": 7}.get(view)
    prev_day = day - dt.timedelta(days=step) if step else (start - dt.timedelta(days=1)).replace(day=1) \
        if view == "month" else dt.date(day.year - 1, 1, 1)
    next_day = day + dt.timedelta(days=step) if step else end + dt.timedelta(days=1)
    return render_template("activities/calendar.html", view=view, views=VIEWS, day=day, start=start, end=end,
                           by_day=by_day, total=len(rows), std=std, standards=Act.STANDARDS, prev_day=prev_day,
                           next_day=next_day, levels=Act.LEVELS, today=timefmt.today())


@bp.route("/calendar/definitions")
@security.require("calendar")
def definitions():
    state = request.args.get("state") if request.args.get("state") in ("proposed", "active", "inactive") else "proposed"
    cond = {"proposed": "NOT d.is_active AND d.deactivated_at IS NULL", "active": "d.is_active",
            "inactive": "NOT d.is_active AND d.deactivated_at IS NOT NULL"}[state]
    rows = db.fetch_all(
        f"""SELECT d.*, u.full_name AS responsible_name, doc.public_id AS doc_public_id
              FROM activity_definitions d LEFT JOIN users u ON u.id = d.responsible_user_id
              LEFT JOIN documents doc ON doc.id = d.document_id
             WHERE {cond} ORDER BY d.standard, d.source, d.code_norm NULLS LAST, d.level, d.id""")
    counts = db.fetch_one("""SELECT count(*) FILTER (WHERE NOT is_active AND deactivated_at IS NULL) AS proposed,
                                    count(*) FILTER (WHERE is_active) AS active,
                                    count(*) FILTER (WHERE NOT is_active AND deactivated_at IS NOT NULL) AS inactive
                               FROM activity_definitions""")
    users = db.fetch_all("SELECT id, full_name, email FROM users WHERE is_active ORDER BY full_name")
    regs = db.fetch_all("SELECT id, name FROM registers WHERE %s OR NOT restricted ORDER BY standard, name",
                        (security.can("registers_restricted"),))
    return render_template("activities/definitions.html", rows=rows, state=state, counts=counts, users=users,
                           registers=regs, periodicity=Act.PERIODICITY, levels=Act.LEVELS, standards=Act.STANDARDS)


@bp.post("/calendar/propose")
@security.require("calendar", "approve")
def propose():
    try:
        res = Act.propose(g.user, _client())
    except (D.DocError, GoogleAuthError) as exc:
        flash(str(exc), "error")
    else:
        flash(f"Нови предлози: {res['created']} (видени {res['seen']}). Рокови за преглед без година во табелата: "
              f"{res['no_year']} (земена {Act.REVIEW_YEAR_DEFAULT}, потоа годишно)."
              + (f" Непрепознаена периодичност: {len(res['unparsed'])}." if res["unparsed"] else ""),
              "warning" if res["unparsed"] else "success")
        for u in res["unparsed"][:15]:
            flash(f"Непрепознато: {u}", "warning")
    return redirect(url_for("activities.definitions"))


@bp.post("/calendar/definitions/<int:def_id>/confirm")
@security.require("calendar", "approve")
def confirm(def_id: int):
    try:
        n = Act.confirm(def_id, request.form, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Активноста е потврдена. Создадени задачи: {n}.", "success")
    return redirect(url_for("activities.definitions"))


@bp.post("/calendar/definitions/<int:def_id>/deactivate")
@security.require("calendar", "approve")
def deactivate(def_id: int):
    try:
        n = Act.deactivate(def_id, request.form.get("reason"), g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Активноста е деактивирана. Откажани идни задачи: {n}.", "success")
    return redirect(url_for("activities.definitions", state="active"))


@bp.route("/tasks/")
@security.require("tasks")
def task_center():
    daily_plan()
    all_users = security.can("tasks", "approve")
    who = request.args.get("user") or ""
    user_id = int(who) if all_users and who.isdigit() else (None if all_users and who == "all" else g.user["id"])
    users = db.fetch_all("SELECT id, full_name FROM users WHERE is_active ORDER BY full_name") if all_users else []
    return render_template("activities/tasks.html", groups=Act.my_groups(user_id), users=users, user_id=user_id,
                           all_users=all_users, levels=Act.LEVELS, standards=Act.STANDARDS, today=timefmt.today())


@bp.route("/tasks/<int:task_id>", methods=["GET", "POST"])
@security.require("tasks")
def task_detail(task_id: int):
    try:
        t = Act.task(task_id)
    except D.DocError:
        abort(404)
    if request.method == "POST":
        if not security.can("tasks", "edit"):
            abort(403)
        try:
            Act.close_task(task_id, request.form, request.files.get("evidence_file"), g.user,
                           security.can("tasks", "approve"), security.can("registers_restricted"))
        except D.DocError as exc:
            flash(str(exc), "error")
        else:
            flash("Задачата е затворена со доказ.", "success")
            return redirect(url_for("activities.task_center"))
    return render_template("activities/task.html", t=Act.task(task_id), levels=Act.LEVELS, standards=Act.STANDARDS,
                           today=timefmt.today(), can_close=security.can("tasks", "edit") and t["status"] == "open"
                           and (t["responsible_user_id"] == g.user["id"] or security.can("tasks", "approve")))


@bp.post("/tasks/event/<int:def_id>")
@security.require("tasks", "create")
def open_event(def_id: int):
    try:
        tid = Act.open_event_task(def_id, g.user)
    except D.DocError as exc:
        flash(str(exc), "error")
        return redirect(url_for("activities.task_center"))
    return redirect(url_for("activities.task_detail", task_id=tid))


@bp.route("/tasks/<int:task_id>/evidence")
@security.require("tasks")
def evidence_file(task_id: int):
    t = db.fetch_one("SELECT evidence_sha256, evidence_ref FROM activity_tasks WHERE id = %s", (task_id,))
    f = D.stored_file(t["evidence_sha256"]) if t and t["evidence_sha256"] else None
    if not f:
        abort(404)
    name = (t["evidence_ref"] or "dokaz").replace('"', "").replace("/", "-")[:120]
    ascii_name = name.encode("ascii", "ignore").decode() or "dokaz"
    return Response(bytes(f["content"]), mimetype=f["mime_type"], headers={
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"})
