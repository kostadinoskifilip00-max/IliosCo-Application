"""Најава, сесии, CSRF и дозволи."""
from app import db
from tests.conftest import (
    ADMIN_EMAIL,
    ADMIN_INITIAL,
    ADMIN_PASSWORD,
    csrf_of,
    login,
    post,
)


def test_bootstrap_admin_must_change_password(client):
    r = login(client, ADMIN_EMAIL, ADMIN_INITIAL)
    assert r.status_code == 302 and r.headers["Location"].endswith("/password")
    # секоја друга страница пренасочува кон промена на лозинка
    assert client.get("/").headers["Location"].endswith("/password")


def test_wrong_password_generic_message_and_lockout(app, client):
    for _ in range(4):
        r = login(client, ADMIN_EMAIL, "pogresna-lozinka-1")
        assert "Погрешна е-пошта или лозинка." in r.get_data(as_text=True)
    r = login(client, ADMIN_EMAIL, "pogresna-lozinka-1")
    assert "заклучена" in r.get_data(as_text=True)
    # дури и точната лозинка не работи додека е заклучена
    r = login(client, ADMIN_EMAIL, ADMIN_INITIAL)
    assert "заклучена" in r.get_data(as_text=True)
    with app.app_context():
        actions = [r["action"] for r in db.fetch_all("SELECT action FROM audit_log ORDER BY id")]
    assert actions.count("auth.login_failed") == 5 and "auth.locked" in actions


def test_unknown_email_same_message(client):
    r = login(client, "nema@ilios.mk", "bilo-sto-123")
    assert "Погрешна е-пошта или лозинка." in r.get_data(as_text=True)


def test_csrf_required(admin_client):
    r = admin_client.post("/admin/settings", data={"root_folder": "x"})
    # без токен: барањето се одбива и ништо не се зачувува
    assert r.status_code == 302
    page = admin_client.get("/admin/settings").get_data(as_text=True)
    assert 'value="x"' not in page


def test_cross_origin_post_rejected(admin_client):
    token = csrf_of(admin_client.get("/").get_data(as_text=True))
    r = admin_client.post("/integration/run", data={"csrf_token": token},
                          headers={"Origin": "https://napagjac.example"})
    assert r.status_code == 302
    with admin_client.application.app_context():
        assert db.fetch_val("SELECT count(*) FROM discovery_runs") == 0


def test_logout_revokes_session(admin_client):
    assert admin_client.get("/").status_code == 200
    r = post(admin_client, "/logout")
    assert r.status_code == 302
    assert admin_client.get("/").status_code == 302  # назад на најава


def test_security_headers(admin_client):
    r = admin_client.get("/")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Cache-Control"] == "no-store"


def test_healthz_public(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/health").get_json()["database"] is True


def test_operator_cannot_open_settings_or_integration(admin_client, app):
    r = post(admin_client, "/admin/users/new", {"full_name": "Оператор Тест", "email": "operator@ilios.mk",
                                                "roles": ["operator"], "password": "Smena-Lozinka-1"},
             page="/admin/users/new")
    assert r.status_code == 302
    post(admin_client, "/logout")
    login(admin_client, "operator@ilios.mk", "Smena-Lozinka-1")
    post(admin_client, "/password", {"current_password": "Smena-Lozinka-1", "new_password": "Rabota-Nova-22",
                                     "new_password_repeat": "Rabota-Nova-22"}, page="/password")
    assert admin_client.get("/").status_code == 200
    assert admin_client.get("/admin/settings").status_code == 403
    assert admin_client.get("/integration/").status_code == 403
    assert admin_client.get("/admin/audit").status_code == 403
    assert admin_client.get("/api/v1/discovery/runs").status_code == 403
    # мени: нема линк до Поставки ни до Интеграција
    home = admin_client.get("/").get_data(as_text=True)
    assert 'href="/admin/settings"' not in home and 'href="/integration/"' not in home


def test_password_may_not_contain_email_name(admin_client):
    r = post(admin_client, "/admin/users/new", {"full_name": "Оператор", "email": "operator@ilios.mk",
                                                "roles": ["operator"], "password": "Operator-Lozinka-1"},
             page="/admin/users/new")
    assert r.status_code == 200 and "името од е-поштата" in r.get_data(as_text=True)


def test_password_rules(admin_client):
    r = post(admin_client, "/password", {"current_password": ADMIN_PASSWORD, "new_password": "kratka",
                                         "new_password_repeat": "kratka"}, page="/password")
    assert r.status_code == 200
    assert "најмалку 10 знаци" in r.get_data(as_text=True)


def test_api_me(admin_client):
    data = admin_client.get("/api/v1/me").get_json()
    assert data["email"] == ADMIN_EMAIL and "administrator" in data["roles"]
    assert "approve" in data["permissions"]["discovery"]
