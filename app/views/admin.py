"""Корисници и одговорности, улоги и дозволи, поставки и Audit Trail."""
from __future__ import annotations

import datetime as dt
import re
import secrets
import string

import psycopg
from flask import (
    Blueprint,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import audit, db, security, settings_store, timefmt
from ..catalog import ACTION_LABELS, ACTIONS, MODULES
from ..discovery import analysis as A
from ..google import valid_id

bp = Blueprint("admin", __name__, url_prefix="/admin")

STANDARD_LABELS = {"IFS": "IFS Food v8", "GLOBALGAP": "GlobalG.A.P.", "BOTH": "Двата стандарда"}


def _roles():
    return db.fetch_all("SELECT * FROM roles ORDER BY sort_order")


def _temp_password() -> str:
    alphabet = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(14))
        if any(c.isdigit() for c in pw) and any(c.isalpha() for c in pw):
            return pw


def _active_admins(exclude_user: int | None = None) -> int:
    return db.fetch_val(
        """
        SELECT count(DISTINCT u.id) FROM users u
          JOIN user_roles ur ON ur.user_id = u.id
          JOIN roles r ON r.id = ur.role_id AND r.code = 'administrator'
         WHERE u.is_active AND (%s::bigint IS NULL OR u.id <> %s::bigint)
        """,
        (exclude_user, exclude_user),
    )


def _user_snapshot(user_id: int) -> dict:
    u = db.fetch_one("SELECT id, email, full_name, department, job_title, is_active FROM users WHERE id = %s",
                     (user_id,))
    u["roles"] = security.user_role_codes(user_id)
    return u


# ------------------------------------------------------------------ корисници
@bp.route("/users")
@security.require("users")
def users():
    rows = db.fetch_all(
        """
        SELECT u.*, coalesce(string_agg(r.name, ', ' ORDER BY r.sort_order), '') AS role_names
          FROM users u
          LEFT JOIN user_roles ur ON ur.user_id = u.id
          LEFT JOIN roles r ON r.id = ur.role_id
         GROUP BY u.id
         ORDER BY u.is_active DESC, u.full_name
        """
    )
    return render_template("admin/users.html", users=rows, now=dt.datetime.now(dt.timezone.utc))


def _read_user_form():
    data = {
        "full_name": (request.form.get("full_name") or "").strip(),
        "email": (request.form.get("email") or "").strip().lower(),
        "department": (request.form.get("department") or "").strip() or None,
        "job_title": (request.form.get("job_title") or "").strip() or None,
    }
    role_codes = request.form.getlist("roles")
    valid = {r["code"] for r in _roles()}
    return data, [c for c in role_codes if c in valid]


def _validate_user(data: dict, role_codes: list[str]) -> list[str]:
    errors = []
    if not data["full_name"]:
        errors.append("Внесете име и презиме.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", data["email"] or ""):    # исто правило како во базата
        errors.append("Внесете валидна е-пошта.")
    if not role_codes:
        errors.append("Изберете барем една улога.")
    return errors


@bp.route("/users/new", methods=["GET", "POST"])
@security.require("users", "create")
def user_new():
    errors: list[str] = []
    data, role_codes = {"full_name": "", "email": "", "department": "", "job_title": ""}, []
    if request.method == "POST":
        data, role_codes = _read_user_form()
        errors = _validate_user(data, role_codes)
        password = request.form.get("password") or ""
        generated = not password
        if generated:
            password = _temp_password()
        else:
            errors.extend(security.password_problems(password, data["email"]))
        if not errors:
            try:
                with db.tx():
                    uid = db.fetch_val(
                        """
                        INSERT INTO users (email, full_name, department, job_title, password_hash, must_change_password)
                        VALUES (%s, %s, %s, %s, %s, true) RETURNING id
                        """,
                        (data["email"], data["full_name"], data["department"], data["job_title"],
                         security.hash_password(password)),
                    )
                    for code in role_codes:
                        db.execute(
                            "INSERT INTO user_roles (user_id, role_id, granted_by) "
                            "SELECT %s, id, %s FROM roles WHERE code = %s",
                            (uid, g.user["id"], code),
                        )
                    audit.log("user.created", entity_type="user", entity_id=uid, summary=data["email"],
                              after={**data, "roles": role_codes})
            except psycopg.errors.UniqueViolation:
                errors.append("Корисник со оваа е-пошта веќе постои.")
            else:
                if generated:
                    flash(f"Корисникот е создаден. Привремена лозинка (се прикажува само сега): {password}", "warning")
                else:
                    flash("Корисникот е создаден. При првата најава мора да ја смени лозинката.", "success")
                return redirect(url_for("admin.user_edit", user_id=uid))
    return render_template("admin/user_form.html", user=None, data=data, role_codes=role_codes, roles=_roles(),
                           errors=errors)


@bp.route("/users/<int:user_id>", methods=["GET", "POST"])
@security.require("users")
def user_edit(user_id: int):
    user = db.fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    errors: list[str] = []
    role_codes = security.user_role_codes(user_id)
    data = {k: user[k] or "" for k in ("full_name", "email", "department", "job_title")}
    if request.method == "POST":
        if not security.can("users", "edit"):
            abort(403)
        data, new_roles = _read_user_form()
        data["email"] = user["email"]  # е-поштата е идентитет; не се менува
        errors = _validate_user(data, new_roles)
        if "administrator" in role_codes and "administrator" not in new_roles and _active_admins(user_id) == 0:
            errors.append("Ова е последниот активен администратор — улогата не може да се одземе.")
        if not errors:
            before = _user_snapshot(user_id)
            with db.tx():
                db.execute("UPDATE users SET full_name = %s, department = %s, job_title = %s WHERE id = %s",
                           (data["full_name"], data["department"], data["job_title"], user_id))
                removed = set(role_codes) - set(new_roles)
                added = set(new_roles) - set(role_codes)
                if removed:
                    db.execute(
                        "DELETE FROM user_roles WHERE user_id = %s "
                        "AND role_id IN (SELECT id FROM roles WHERE code = ANY(%s))",
                        (user_id, sorted(removed)),
                    )
                for code in sorted(added):
                    db.execute(
                        "INSERT INTO user_roles (user_id, role_id, granted_by) "
                        "SELECT %s, id, %s FROM roles WHERE code = %s",
                        (user_id, g.user["id"], code),
                    )
                after = _user_snapshot(user_id)
                b, a = audit.diff(before, after)
                if a:
                    action = "user.roles_changed" if set(b) == {"roles"} else "user.updated"
                    audit.log(action, entity_type="user", entity_id=user_id, summary=user["email"], before=b, after=a)
            flash("Промените се зачувани.", "success")
            return redirect(url_for("admin.user_edit", user_id=user_id))
        role_codes = new_roles
    resp = db.fetch_all(
        "SELECT r.*, c.full_name AS created_by_name FROM responsibilities r "
        "LEFT JOIN users c ON c.id = r.created_by WHERE r.user_id = %s ORDER BY r.valid_to NULLS FIRST, r.valid_from DESC",
        (user_id,),
    )
    return render_template("admin/user_form.html", user=user, data=data, role_codes=role_codes, roles=_roles(),
                           errors=errors, responsibilities=resp, standard_labels=STANDARD_LABELS,
                           today=timefmt.today())


@bp.route("/users/<int:user_id>/active", methods=["POST"])
@security.require("users", "edit")
def user_toggle_active(user_id: int):
    user = db.fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    if user_id == g.user["id"]:
        flash("Не можете да ја деактивирате сопствената сметка.", "error")
        return redirect(url_for("admin.user_edit", user_id=user_id))
    activate = not user["is_active"]
    if not activate and "administrator" in security.user_role_codes(user_id) and _active_admins(user_id) == 0:
        flash("Ова е последниот активен администратор.", "error")
        return redirect(url_for("admin.user_edit", user_id=user_id))
    with db.tx():
        db.execute("UPDATE users SET is_active = %s, failed_logins = 0, locked_until = NULL WHERE id = %s",
                   (activate, user_id))
        if not activate:
            security.revoke_user_sessions(user_id)
        audit.log("user.reactivated" if activate else "user.deactivated", entity_type="user", entity_id=user_id,
                  summary=user["email"], before={"is_active": user["is_active"]}, after={"is_active": activate})
    flash("Корисникот е повторно активен." if activate else "Корисникот е деактивиран; сите сесии се прекинати.",
          "success")
    return redirect(url_for("admin.user_edit", user_id=user_id))


@bp.route("/users/<int:user_id>/reset-password", methods=["POST"])
@security.require("users", "edit")
def user_reset_password(user_id: int):
    user = db.fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    password = _temp_password()
    with db.tx():
        db.execute(
            "UPDATE users SET password_hash = %s, must_change_password = true, failed_logins = 0, "
            "locked_until = NULL WHERE id = %s",
            (security.hash_password(password), user_id),
        )
        security.revoke_user_sessions(user_id)
        audit.log("user.password_reset", entity_type="user", entity_id=user_id, summary=user["email"])
    flash(f"Нова привремена лозинка за {user['email']} (се прикажува само сега): {password}", "warning")
    return redirect(url_for("admin.user_edit", user_id=user_id))


@bp.route("/users/<int:user_id>/responsibilities", methods=["POST"])
@security.require("users", "edit")
def responsibility_add(user_id: int):
    if not db.fetch_val("SELECT 1 FROM users WHERE id = %s", (user_id,)):
        abort(404)
    area = (request.form.get("area") or "").strip()
    standard = request.form.get("standard") or None
    description = (request.form.get("description") or "").strip() or None
    try:
        valid_from = dt.date.fromisoformat(request.form.get("valid_from") or timefmt.today().isoformat())
    except ValueError:
        valid_from = None
    if not area or (standard and standard not in STANDARD_LABELS) or valid_from is None:
        flash("Внесете подрачје на одговорност и валиден датум.", "error")
        return redirect(url_for("admin.user_edit", user_id=user_id) + "#odgovornosti")
    with db.tx():
        rid = db.fetch_val(
            "INSERT INTO responsibilities (user_id, area, standard, description, valid_from, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (user_id, area, standard, description, valid_from, g.user["id"]),
        )
        audit.log("responsibility.added", entity_type="responsibility", entity_id=rid, summary=area,
                  after={"user_id": user_id, "area": area, "standard": standard, "description": description,
                         "valid_from": valid_from})
    flash("Одговорноста е додадена.", "success")
    return redirect(url_for("admin.user_edit", user_id=user_id) + "#odgovornosti")


@bp.route("/responsibilities/<int:rid>/end", methods=["POST"])
@security.require("users", "edit")
def responsibility_end(rid: int):
    r = db.fetch_one("SELECT * FROM responsibilities WHERE id = %s", (rid,))
    if not r:
        abort(404)
    if r["valid_to"] is None:
        end = max(timefmt.today(), r["valid_from"])
        with db.tx():
            db.execute("UPDATE responsibilities SET valid_to = %s WHERE id = %s", (end, rid))
            audit.log("responsibility.ended", entity_type="responsibility", entity_id=rid, summary=r["area"],
                      before={"valid_to": None}, after={"valid_to": end})
        flash("Одговорноста е затворена (историјата е зачувана).", "success")
    return redirect(url_for("admin.user_edit", user_id=r["user_id"]) + "#odgovornosti")


# ------------------------------------------------------------------ улоги и дозволи
@bp.route("/roles", methods=["GET"])
@security.require("users")
def roles():
    all_roles = _roles()
    code = request.args.get("role") or all_roles[1]["code"]
    role = next((r for r in all_roles if r["code"] == code), None)
    if role is None:
        abort(404)
    perms = {r["module_code"]: r for r in db.fetch_all(
        "SELECT * FROM role_permissions WHERE role_id = %s", (role["id"],))}
    counts = {r["role_id"]: r["n"] for r in db.fetch_all(
        "SELECT ur.role_id, count(*) AS n FROM user_roles ur JOIN users u ON u.id = ur.user_id "
        "WHERE u.is_active GROUP BY ur.role_id")}
    return render_template("admin/roles.html", roles=all_roles, role=role, perms=perms, modules=MODULES,
                           actions=ACTIONS, action_labels=ACTION_LABELS, counts=counts)


@bp.route("/roles/<code>", methods=["POST"])
@security.require("users", "edit")
def roles_save(code: str):
    role = db.fetch_one("SELECT * FROM roles WHERE code = %s", (code,))
    if not role:
        abort(404)
    if code == "administrator":
        flash("Администраторот секогаш има целосен пристап; неговите дозволи не се менуваат.", "info")
        return redirect(url_for("admin.roles", role=code))
    before, after = {}, {}
    current = {r["module_code"]: r for r in db.fetch_all("SELECT * FROM role_permissions WHERE role_id = %s",
                                                         (role["id"],))}
    with db.tx():
        for m in MODULES:
            new = {a: request.form.get(f"{m.code}:{a}") == "on" for a in ACTIONS}
            if new["create"] or new["edit"] or new["approve"] or new["archive"]:
                new["read"] = True  # без читање другите права немаат смисла
            old = {a: bool(current.get(m.code, {}).get(f"can_{a}")) for a in ACTIONS}
            if new != old:
                before[m.code] = sorted(a for a in ACTIONS if old[a])
                after[m.code] = sorted(a for a in ACTIONS if new[a])
                db.execute(
                    """
                    INSERT INTO role_permissions (role_id, module_code, can_read, can_create, can_edit, can_approve,
                                                  can_archive, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (role_id, module_code) DO UPDATE SET
                      can_read = EXCLUDED.can_read, can_create = EXCLUDED.can_create, can_edit = EXCLUDED.can_edit,
                      can_approve = EXCLUDED.can_approve, can_archive = EXCLUDED.can_archive, updated_at = now()
                    """,
                    (role["id"], m.code, *[new[a] for a in ACTIONS]),
                )
        if after:
            audit.log("role.permissions_changed", entity_type="role", entity_id=code, summary=role["name"],
                      before=before, after=after)
    flash("Дозволите се зачувани." if after else "Нема промени.", "success" if after else "info")
    return redirect(url_for("admin.roles", role=code))


# ------------------------------------------------------------------ поставки
@bp.route("/settings", methods=["GET", "POST"])
@security.require("settings")
def settings():
    values = settings_store.get_all()
    errors: list[str] = []
    form = None
    if request.method == "POST":
        if not security.can("settings", "edit"):
            abort(403)
        form = request.form
        changes: dict = {}
        root_raw = (form.get("root_folder") or "").strip()
        root = A.parse_drive_id(root_raw) if root_raw else ""
        if root_raw and not (root and valid_id(root)):
            errors.append("Коренскиот фолдер: внесете линк до фолдерот или неговиот ID.")
        changes["drive.root_folder_id"] = root or ""
        # Иста форма за двете мапи: IFS (постојните полиња) и GlobalG.A.P. (полиња со „gg_“).
        for f, file_key, prefix, lbl in (("", "drive.master_mapping_file_id", "mapping", "Master Mapping"),
                                         ("gg_", "drive.gg_mapping_file_id", "gg_mapping",
                                          "Master Mapping GlobalG.A.P.")):
            mm_raw = (form.get(f"{f}master_mapping") or "").strip()
            mm = A.parse_drive_id(mm_raw) if mm_raw else ""
            if mm_raw and not (mm and valid_id(mm)):
                errors.append(f"{lbl}: внесете линк до табелата или нејзиниот ID.")
            changes[file_key] = mm or ""
            changes[f"{prefix}.sheet_title"] = (form.get(f"{f}sheet_title") or "").strip()
            hr = (form.get(f"{f}header_row") or "").strip()
            if hr and not (hr.isdigit() and 1 <= int(hr) <= 100):
                errors.append(f"{lbl}: редот со заглавија мора да е број од 1 до 100.")
            changes[f"{prefix}.header_row"] = int(hr) if hr.isdigit() else None
            cols = {}
            for role in A.ROLE_LABELS:
                v = (form.get(f"{f}col_{role}") or "").strip()
                if v:
                    cols[role] = v
            changes[f"{prefix}.columns"] = cols
        if changes["drive.gg_mapping_file_id"] and \
                changes["drive.gg_mapping_file_id"] == changes["drive.master_mapping_file_id"]:
            errors.append("Master Mapping за IFS и за GlobalG.A.P. не смее да биде истата табела.")
        regex = (form.get("code_regex") or "").strip()
        if regex:
            try:
                import re

                re.compile(regex)
            except re.error as exc:
                errors.append(f"Шаблонот за кодови не е валиден регуларен израз: {exc}")
        changes["discovery.code_regex"] = regex
        for key, lo, hi in (("discovery.max_items", 100, 200000), ("discovery.max_depth", 1, 100),
                            ("discovery.register_profile_limit", 0, 1000), ("discovery.max_excel_mb", 1, 100)):
            raw = (form.get(key.split(".")[1]) or "").strip()
            if not raw.isdigit() or not (lo <= int(raw) <= hi):
                errors.append(f"{settings_store.LABELS[key]}: внесете број од {lo} до {hi}.")
            else:
                changes[key] = int(raw)
        for key in ("periods.ifs_start_month", "periods.gg_start_month", "periods.gg_season_end_month"):
            raw = (form.get(key.split(".")[1]) or "").strip()
            if raw and not (raw.isdigit() and 1 <= int(raw) <= 12):
                errors.append(f"{settings_store.LABELS[key]}: внесете месец од 1 до 12.")
            else:
                changes[key] = int(raw) if raw else None
        if not errors:
            changed = settings_store.save(changes, g.user)
            flash("Поставките се зачувани." if changed else "Нема промени.", "success" if changed else "info")
            return redirect(url_for("admin.settings"))
    from .. import mail
    return render_template("admin/settings.html", values=values, form=form, errors=errors,
                           role_labels=A.ROLE_LABELS, default_regex=A.DEFAULT_CODE_PATTERN,
                           mail_missing=mail.missing(), mail_missing_msg=mail.MISSING_MSG,
                           mail_last=settings_store.get("mail.digest_last"))


@bp.post("/settings/mail-test")
@security.require("settings", "edit")
def mail_test():
    from .. import mail
    from ..doccontrol import DocError
    try:
        mail.send_test(g.user)
    except DocError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Пробната порака е испратена до {g.user['email']}.", "success")
    return redirect(url_for("admin.settings"))


# ------------------------------------------------------------------ Audit Trail
@bp.route("/audit")
@security.require("audit_trail")
def audit_list():
    q = (request.args.get("q") or "").strip()
    action = request.args.get("action") or ""
    actor = request.args.get("actor") or ""
    date_from = request.args.get("from") or ""
    date_to = request.args.get("to") or ""
    page = max(int(request.args.get("page", 1) or 1), 1)
    per_page = 50
    where, params = ["true"], {}
    if q:
        where.append("(a.summary ILIKE %(q)s OR a.entity_id ILIKE %(q)s OR a.actor_label ILIKE %(q)s)")
        params["q"] = f"%{q}%"
    if action in audit.ACTION_LABELS:
        where.append("a.action = %(action)s")
        params["action"] = action
    if actor.isdigit():
        where.append("a.actor_user_id = %(actor)s")
        params["actor"] = int(actor)
    for key, op, val in (("from", ">=", date_from), ("to", "<", date_to)):
        try:
            d = dt.date.fromisoformat(val) if val else None
        except ValueError:
            d = None
        if d:
            if key == "to":
                d = d + dt.timedelta(days=1)
            where.append(f"a.occurred_at {op} %({key})s")
            params[key] = d
    w = " AND ".join(where)
    total = db.fetch_val(f"SELECT count(*) FROM audit_log a WHERE {w}", params)
    params.update(limit=per_page, offset=(page - 1) * per_page)
    rows = db.fetch_all(f"SELECT a.* FROM audit_log a WHERE {w} ORDER BY a.id DESC LIMIT %(limit)s OFFSET %(offset)s",
                        params)
    actors = db.fetch_all("SELECT id, full_name, email FROM users ORDER BY full_name")
    return render_template("admin/audit.html", rows=rows, total=total, page=page, per_page=per_page, q=q,
                           action=action, actor=actor, date_from=date_from, date_to=date_to, actors=actors,
                           action_labels=audit.ACTION_LABELS)


@bp.route("/audit/verify", methods=["POST"])
@security.require("audit_trail")
def audit_verify():
    result = audit.verify()
    audit.log("audit.verified", entity_type="audit_log",
              summary=f"{'Во ред' if result['ok'] else 'ПРОБЛЕМ'}: проверени {result['checked']} записи",
              after={"ok": result["ok"], "checked": result["checked"], "first_bad_id": result["first_bad_id"],
                     "last_hash": result["last_hash"]})
    if result["ok"]:
        flash(f"Интегритетот е потврден: {result['checked']} записи, синџирот е целосен. "
              f"Последен хаш: {result['last_hash']}", "success")
    else:
        flash(f"ПРОБЛЕМ со интегритетот кај запис #{result['first_bad_id']}: {result['message']}", "error")
    return redirect(url_for("admin.audit_list"))
