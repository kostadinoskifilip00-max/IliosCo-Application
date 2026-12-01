from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from .. import audit, db, security

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("dashboard.index"))
    error = None
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        user, error = security.authenticate(email, request.form.get("password", ""))
        if user:
            nxt = security.safe_next(request.form.get("next") or request.args.get("next"))
            if user["must_change_password"]:
                return redirect(url_for("auth.change_password"))
            return redirect(nxt or url_for("dashboard.index"))
    return render_template("login.html", error=error, email=email, next=request.args.get("next", ""))


@bp.route("/logout", methods=["POST"])
def logout():
    if g.user is not None:
        with db.tx():
            audit.log("auth.logout", entity_type="user", entity_id=g.user["id"])
            security.end_session()
    else:
        g.clear_session_cookie = True
    flash("Одјавени сте.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/password", methods=["GET", "POST"])
@security.login_required
def change_password():
    errors: list[str] = []
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        repeat = request.form.get("new_password_repeat", "")
        row = db.fetch_one("SELECT password_hash FROM users WHERE id = %s", (g.user["id"],))
        if not security.verify_password(row["password_hash"], current):
            errors.append("Тековната лозинка не е точна.")
        if new != repeat:
            errors.append("Новите лозинки не се совпаѓаат.")
        if new == current:
            errors.append("Новата лозинка мора да се разликува од тековната.")
        errors.extend(security.password_problems(new, g.user["email"]))
        if not errors:
            with db.tx():
                db.execute(
                    "UPDATE users SET password_hash = %s, must_change_password = false, "
                    "password_changed_at = now() WHERE id = %s",
                    (security.hash_password(new), g.user["id"]),
                )
                security.revoke_user_sessions(g.user["id"], except_current=True)
                audit.log("auth.password_changed", entity_type="user", entity_id=g.user["id"])
            flash("Лозинката е променета.", "success")
            return redirect(url_for("dashboard.index"))
    return render_template("password.html", errors=errors, forced=g.user["must_change_password"])
