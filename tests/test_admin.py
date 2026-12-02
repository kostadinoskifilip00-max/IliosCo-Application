"""Корисници, одговорности, дозволи, поставки и Audit Trail."""
from app import db
from tests.conftest import ADMIN_EMAIL, post


def _user_id(app, email):
    with app.app_context():
        return db.fetch_val("SELECT id FROM users WHERE lower(email) = %s", (email,))


def test_create_user_generated_password_and_duplicate(admin_client, app):
    r = post(admin_client, "/admin/users/new", {"full_name": "Марија Квалитет", "email": "Marija@Ilios.mk",
                                                "roles": ["quality_manager"]}, page="/admin/users/new")
    assert r.status_code == 302
    page = admin_client.get(r.headers["Location"]).get_data(as_text=True)
    assert "Привремена лозинка" in page
    r2 = post(admin_client, "/admin/users/new", {"full_name": "Друга", "email": "marija@ilios.mk",
                                                 "roles": ["operator"]}, page="/admin/users/new")
    assert "веќе постои" in r2.get_data(as_text=True)


def test_last_admin_protection(admin_client, app):
    uid = _user_id(app, ADMIN_EMAIL)
    r = post(admin_client, f"/admin/users/{uid}", {"full_name": "Ана Администратор", "roles": ["management"]},
             page=f"/admin/users/{uid}")
    assert "последниот активен администратор" in r.get_data(as_text=True)
    r = post(admin_client, f"/admin/users/{uid}/active", page=f"/admin/users/{uid}", follow_redirects=True)
    assert "сопствената сметка" in r.get_data(as_text=True)


def test_roles_change_is_audited_with_diff(admin_client, app):
    post(admin_client, "/admin/users/new", {"full_name": "Петар Оддел", "email": "petar@ilios.mk",
                                            "roles": ["operator"]}, page="/admin/users/new")
    uid = _user_id(app, "petar@ilios.mk")
    post(admin_client, f"/admin/users/{uid}", {"full_name": "Петар Оддел", "department": "Прием",
                                               "roles": ["operator", "department_responsible"]},
         page=f"/admin/users/{uid}")
    with app.app_context():
        row = db.fetch_one("SELECT * FROM audit_log WHERE entity_type = 'user' AND entity_id = %s "
                           "AND action IN ('user.updated', 'user.roles_changed') ORDER BY id DESC LIMIT 1", (str(uid),))
        assert row["after_data"]["roles"] == ["department_responsible", "operator"]
        assert row["after_data"]["department"] == "Прием"
        assert "full_name" not in row["after_data"]  # само промените


def test_deactivate_revokes_sessions(admin_client, app):
    post(admin_client, "/admin/users/new", {"full_name": "Виктор", "email": "viktor@ilios.mk",
                                            "roles": ["auditor"]}, page="/admin/users/new")
    uid = _user_id(app, "viktor@ilios.mk")
    post(admin_client, f"/admin/users/{uid}/active", page=f"/admin/users/{uid}")
    with app.app_context():
        assert db.fetch_val("SELECT is_active FROM users WHERE id = %s", (uid,)) is False


def test_responsibility_add_and_end(admin_client, app):
    uid = _user_id(app, ADMIN_EMAIL)
    post(admin_client, f"/admin/users/{uid}/responsibilities",
         {"area": "Контрола на штетници", "standard": "IFS", "valid_from": "2026-01-01"}, page=f"/admin/users/{uid}")
    with app.app_context():
        rid = db.fetch_val("SELECT id FROM responsibilities WHERE user_id = %s", (uid,))
    post(admin_client, f"/admin/responsibilities/{rid}/end", page=f"/admin/users/{uid}")
    with app.app_context():
        r = db.fetch_one("SELECT * FROM responsibilities WHERE id = %s", (rid,))
        assert r["valid_to"] is not None
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action LIKE 'responsibility.%%'") == 2


def test_permission_matrix_save(admin_client, app):
    r = post(admin_client, "/admin/roles/auditor", {"dashboard:read": "on", "discovery:approve": "on"},
             page="/admin/roles?role=auditor")
    assert r.status_code == 302
    with app.app_context():
        p = db.fetch_one("SELECT * FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                         "WHERE r.code = 'auditor' AND module_code = 'discovery'")
        assert p["can_approve"] and p["can_read"]  # одобрување вклучува и читање
        p2 = db.fetch_one("SELECT * FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                          "WHERE r.code = 'auditor' AND module_code = 'kpi'")
        assert not p2["can_read"]
        assert db.fetch_val("SELECT count(*) FROM audit_log WHERE action = 'role.permissions_changed'") == 1


def test_settings_parse_links_and_validate(admin_client, app):
    r = post(admin_client, "/admin/settings", {
        "root_folder": "https://drive.google.com/drive/folders/1RootFolderIliosDokumentacija00001",
        "master_mapping": "не е линк", "max_items": "20000", "max_depth": "30",
        "register_profile_limit": "100", "max_excel_mb": "15"}, page="/admin/settings")
    assert "Master Mapping: внесете линк" in r.get_data(as_text=True)
    r = post(admin_client, "/admin/settings", {
        "root_folder": "https://drive.google.com/drive/folders/1RootFolderIliosDokumentacija00001",
        "master_mapping": "", "max_items": "20000", "max_depth": "30", "register_profile_limit": "100",
        "max_excel_mb": "15", "col_code": "B", "header_row": "2"}, page="/admin/settings")
    assert r.status_code == 302
    with app.app_context():
        from app import settings_store
        s = settings_store.get_all()
        assert s["drive.root_folder_id"] == "1RootFolderIliosDokumentacija00001"
        assert s["mapping.columns"] == {"code": "B"} and s["mapping.header_row"] == 2
        row = db.fetch_one("SELECT * FROM audit_log WHERE action = 'settings.changed' ORDER BY id DESC LIMIT 1")
        assert row["after_data"]["drive.root_folder_id"] == "1RootFolderIliosDokumentacija00001"


def test_audit_page_and_verify(admin_client):
    page = admin_client.get("/admin/audit").get_data(as_text=True)
    assert "Најава" in page
    r = post(admin_client, "/admin/audit/verify", page="/admin/audit", follow_redirects=True)
    assert "Интегритетот е потврден" in r.get_data(as_text=True)


def test_placeholder_modules_say_not_built(admin_client):
    page = admin_client.get("/m/audit_pack").get_data(as_text=True)
    assert "Овој модул сè уште не е изграден" in page
    assert admin_client.get("/m/discovery").status_code == 302
    assert admin_client.get("/m/nepostoi").status_code == 404
