"""Giriş kapısı: her modül sayfası oturum ister; açık uçlar listesi dardır."""

from __future__ import annotations

import pytest

from app.modules import MODULES
from app.web import is_public_endpoint

#: `index` ucu olmayan modüller (kendi uçları ayrıca denenir).
WITHOUT_INDEX = {"auth", "system"}
MODULES_WITH_INDEX = [name for name in MODULES if name not in WITHOUT_INDEX]


def test_module_list_matches_contract():
    assert sorted(MODULES) == sorted(
        [
            "auth",
            "dashboard",
            "companies",
            "outreach",
            "jobs",
            "applications",
            "cv",
            "ats",
            "cover_letters",
            "interviews",
            "reminders",
            "community",
            "settings",
            "admin",
            "system",
        ]
    )


def test_every_module_registers_a_blueprint_with_its_own_name(app):
    assert set(MODULES) <= set(app.blueprints)
    for name in MODULES_WITH_INDEX:
        assert f"{name}.index" in app.view_functions


@pytest.mark.parametrize("name", MODULES_WITH_INDEX)
def test_index_redirects_to_login_when_logged_out(app, client, name):
    with app.test_request_context():
        from flask import url_for

        path = url_for(f"{name}.index")
    response = client.get(path)
    assert response.status_code == 302
    assert response.headers["Location"].startswith("/auth/login")


@pytest.mark.parametrize("name", MODULES_WITH_INDEX)
def test_index_renders_when_logged_in(app, client, admin_user, login, name):
    with app.test_request_context():
        from flask import url_for

        path = url_for(f"{name}.index")
    login(client, admin_user)
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "<title>" in html
    assert 'id="main"' in html
    assert 'lang="tr"' in html


def test_url_prefixes(app):
    expected = {
        "dashboard.index": "/",
        "companies.index": "/companies/",
        "outreach.index": "/outreach/",
        "jobs.index": "/jobs/",
        "applications.index": "/applications/",
        "cv.index": "/cv/",
        "ats.index": "/ats/",
        "cover_letters.index": "/cover-letters/",
        "interviews.index": "/interviews/",
        "reminders.index": "/reminders/",
        "community.index": "/community/",
        "settings.index": "/settings/",
        "admin.index": "/admin/",
        "system.healthz": "/healthz",
        "system.tasks": "/system/tasks",
        "auth.login": "/auth/login",
    }
    rules = {rule.endpoint: rule.rule for rule in app.url_map.iter_rules()}
    for endpoint, path in expected.items():
        assert rules[endpoint] == path


def test_next_parameter_keeps_requested_page(client):
    response = client.get("/companies/?q=acme")
    assert response.headers["Location"] == "/auth/login?next=/companies/?q%3Dacme"


def test_admin_pages_are_forbidden_for_regular_users(client, user, login):
    login(client, user)
    response = client.get("/admin/")
    assert response.status_code == 403
    assert "Erişim yok" in response.get_data(as_text=True)


def test_only_expected_endpoints_are_public(app):
    with app.test_request_context():
        public = {rule.endpoint for rule in app.url_map.iter_rules() if is_public_endpoint(rule.endpoint)}
    # `reminders.feed`: takvim (ICS) beslemesi; oturum yerine tahmin edilemeyen belirteçle korunur.
    assert public == {
        "static",
        "auth.login",
        "auth.logout",
        "auth.register",
        # Parola adımından sonra, oturum açılmadan önceki iki adımlı doğrulama sayfaları; ikisi de
        # yalnız parolası doğrulanmış (bekleyen) kullanıcıya yanıt verir.
        "auth.mfa_setup",
        "auth.mfa_verify",
        # Yöneticinin ürettiği tek kullanımlık bağlantıyla parola belirleme; belirteç ve deneme sınırı korur.
        "auth.reset_password",
        "system.healthz",
        "reminders.feed",
    }


def test_no_state_changing_get_routes(app):
    """Durum değiştiren uçlar GET kabul etmez (CSRF koruması POST'a dayanır)."""
    post_only = {
        "auth.logout",
        "system.task_cancel",
        "system.set_pref",
        "community.publish",
        "community.unpublish",
        "community.clone",
    }
    for rule in app.url_map.iter_rules():
        if rule.endpoint in post_only:
            assert "GET" not in rule.methods, rule.endpoint


def test_healthz_is_public_and_minimal(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_htmx_request_gets_redirect_header_instead_of_login_html(client):
    response = client.get("/companies/", headers={"HX-Request": "true"})
    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/auth/login"
    assert response.get_data() == b""


def test_json_request_gets_json_401(client):
    response = client.get("/system/search?q=a", headers={"Accept": "application/json"})
    assert response.status_code == 401
    assert response.get_json()["ok"] is False


def test_post_while_logged_out_redirects_without_next(client):
    response = client.post("/system/prefs", data={"key": "theme", "value": "light"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/auth/login"


def test_unknown_url_is_404_for_everyone(client, user, login):
    assert client.get("/boyle-bir-sayfa-yok").status_code == 404
    login(client, user)
    assert client.get("/boyle-bir-sayfa-yok").status_code == 404


def test_tampered_session_cookie_is_ignored(client, user):
    with client.session_transaction() as session:
        session["_user_id"] = f"{user.id}:yanlis-nonce"
    assert client.get("/").status_code == 302
    with client.session_transaction() as session:
        session["_user_id"] = "abc"
    assert client.get("/").status_code == 302
