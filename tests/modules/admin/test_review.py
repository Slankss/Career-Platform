"""Yönetim: gözden geçirme testleri (CSRF, yönlendirme, palet araması, alan beyaz listesi, kendi satırı,
başka kullanıcıların özel verisinin hiçbir yönetim sayfasında görünmemesi)."""

from __future__ import annotations

import pytest

from app.core import credentials
from app.extensions import db
from app.models import User
from app.modules import admin
from app.modules.admin import service
from tests import factories

SECRET_KEY_VALUE = "jooble-deneme-anahtari-9876"
PRIVATE_TEXTS = ("Gizli Holding", "Gizli başvuru", "gizli-not-icerigi", "ik@gizli.example.com", "Gizli CV")


def post_paths(app, replacements: dict[str, str]) -> set[str]:
    paths = set()
    for rule in app.url_map.iter_rules():
        if rule.endpoint.startswith("admin.") and "POST" in rule.methods:
            path = rule.rule
            for old, new in replacements.items():
                path = path.replace(old, new)
            paths.add(path)
    return paths


class TestCsrf:
    def test_every_post_needs_a_token(self, app_factory, login):
        app = app_factory(WTF_CSRF_ENABLED=True)
        boss = factories.make_user(is_admin=True)
        target = factories.make_user()
        invite = factories.make_invite(boss)
        client = login(app.test_client(), boss)
        paths = post_paths(app, {"<int:id>": str(target.id), "<name>": "jooble"})
        paths.add(f"/admin/invites/{invite.id}/revoke")
        assert len(paths) >= 8
        for path in sorted(paths):
            assert client.post(path, data={"value": "0"}).status_code == 400, path
        db.session.refresh(target)
        assert target.is_active
        assert db.session.get(type(invite), invite.id) is not None


class TestRedirects:
    @pytest.mark.parametrize(
        "target", ["https://kotu.example.com/", "//kotu.example.com", "/\\kotu.example.com"]
    )
    def test_next_must_be_local(self, client, admin_user, other_user, login, target):
        login(client, admin_user)
        response = client.post(f"/admin/users/{other_user.id}/sessions", query_string={"next": target})
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/admin/")

    def test_local_next_is_followed(self, client, admin_user, other_user, login):
        login(client, admin_user)
        response = client.post(
            f"/admin/users/{other_user.id}/sessions", query_string={"next": "/admin/?q=mehmet"}
        )
        assert response.headers["Location"].endswith("/admin/?q=mehmet")


class TestPaletteSearch:
    def provider(self, user_id: int, query: str):
        return admin._search_users(user_id, query, 5)

    def test_regular_user_finds_nobody(self, app, user, other_user):
        with app.test_request_context():
            assert self.provider(user.id, "mehmet") == []

    def test_admin_finds_users_by_email(self, app, admin_user, other_user):
        with app.test_request_context():
            results = self.provider(admin_user.id, "mehmet")
        assert [item.label for item in results] == [other_user.email]

    def test_revoked_admin_loses_search_immediately(self, app, admin_user, other_user):
        second = factories.make_user(is_admin=True)
        service.set_admin(second.id, admin_user.id, False)
        with app.test_request_context():
            assert self.provider(admin_user.id, "mehmet") == []


class TestSourceKeyFields:
    def test_unknown_fields_are_ignored(self, client, admin_user, login):
        login(client, admin_user)
        response = client.post(
            "/admin/job-sources/jooble/key",
            data={"field-api_key": SECRET_KEY_VALUE, "field-is_admin": "1", "field-base_url": "http://kotu"},
        )
        assert response.status_code == 302
        stored = credentials.get_system_setting("jobs.jooble")
        assert stored["api_key"] == SECRET_KEY_VALUE
        assert "is_admin" not in stored
        assert "base_url" not in stored

    def test_source_without_key_fields_cannot_be_written(self, client, admin_user, login):
        login(client, admin_user)
        response = client.post("/admin/job-sources/yok_boyle_kaynak/key", data={"field-api_key": "x"})
        assert response.status_code == 404
        assert credentials.get_system_setting("jobs.yok_boyle_kaynak") is None


class TestOwnRow:
    def test_own_row_offers_no_self_lockout(self, client, admin_user, other_user, login):
        login(client, admin_user)
        html = client.get("/admin/").get_data(as_text=True)
        assert f"/admin/users/{other_user.id}/active" in html
        assert f"/admin/users/{admin_user.id}/active" not in html
        assert f"/admin/users/{admin_user.id}/sessions" in html

    def test_self_lockout_is_still_guarded_on_the_server(self, client, admin_user, login):
        login(client, admin_user)
        demote = client.post(f"/admin/users/{admin_user.id}/admin", query_string={"value": "0"})
        close = client.post(f"/admin/users/{admin_user.id}/active", query_string={"value": "0"})
        assert demote.status_code >= 400
        assert close.status_code >= 400
        db.session.refresh(admin_user)
        assert admin_user.is_admin
        assert admin_user.is_active


class TestNoPrivateData:
    def test_no_admin_page_shows_other_users_records(self, client, admin_user, other_user, login):
        company = factories.make_company(other_user, "Gizli Holding", notes="gizli-not-icerigi")
        factories.make_contact(company, "ik@gizli.example.com")
        factories.make_application(other_user, "Gizli başvuru", notes="gizli-not-icerigi")
        factories.make_resume(other_user, name="Gizli CV")
        factories.make_task_run(
            other_user,
            title="İçe aktarma",
            status="failed",
            error="gizli-not-icerigi",
            log=[{"t": "2026-01-01T00:00:00+00:00", "level": "info", "msg": "ik@gizli.example.com"}],
            result={"note": "gizli-not-icerigi"},
        )
        login(client, admin_user)
        pages = (
            "/admin/",
            "/admin/invites",
            "/admin/job-sources",
            "/admin/settings",
            "/admin/tasks",
            "/admin/audit",
        )
        for path in (*pages, "/admin/?q=gizli", "/admin/tasks?status=failed", "/admin/audit?user=mehmet"):
            html = client.get(path).get_data(as_text=True)
            for text in PRIVATE_TEXTS:
                assert text not in html, (path, text)

    def test_admin_cannot_open_other_users_task_log(self, client, admin_user, other_user, login):
        run = factories.make_task_run(other_user, title="İçe aktarma", status="done")
        login(client, admin_user)
        assert client.get(f"/system/tasks/{run.id}").status_code == 404

    def test_admin_listing_does_not_change_users(self, client, admin_user, other_user, login):
        login(client, admin_user)
        before = (other_user.is_active, other_user.is_admin, other_user.session_nonce)
        for path in (
            "/admin/",
            f"/admin/users/{other_user.id}/active",
            f"/admin/users/{other_user.id}/admin",
        ):
            client.get(path)
        refreshed = db.session.get(User, other_user.id)
        db.session.refresh(refreshed)
        assert (refreshed.is_active, refreshed.is_admin, refreshed.session_nonce) == before


class TestSearch:
    """Yönetim aramaları çekirdek arama yardımcısını kullanır: Türkçe duyarlı, `%` ve `_` düz karakterdir."""

    def _emails(self, query: str) -> list[str]:
        return sorted(user.email for user in db.session.scalars(service.users_query(query)))

    def test_display_name_search_is_turkish_aware(self, app):
        factories.make_user("isik@example.com", display_name="IŞIK Yıldız")
        factories.make_user("deniz@example.com", display_name="Deniz İnce")
        assert self._emails("ışık") == ["isik@example.com"]
        assert self._emails("İNCE") == ["deniz@example.com"]
        assert self._emails("DENIZ@EXAMPLE.COM") == ["deniz@example.com"]

    def test_wildcards_are_literal(self, app):
        factories.make_user("alt_cizgi@example.com", display_name="Yüzde %50")
        factories.make_user("duz@example.com", display_name="Düz Ad")
        assert self._emails("%") == ["alt_cizgi@example.com"]
        assert self._emails("_") == ["alt_cizgi@example.com"]
        assert len(self._emails("")) == 2

    def test_job_source_key_field_names_are_ascii(self):
        """Alan adı bir tanımlayıcıdır; Türkçe büyük harfe çevrilirse "API_KEY" yerine "APİ_KEY" olurdu."""
        field = service.KeyField(
            name="api_key", label="API anahtarı", secret=True, required=True, help="", display=""
        )
        assert field.key == "API_KEY"
